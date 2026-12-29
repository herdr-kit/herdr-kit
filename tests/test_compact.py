# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import json
import os
import time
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
                  sid="sid-1", record=True, name="reviewer", terminal="term-1", **rec):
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
                                        "agent_session": {"value": sid},
                                        **({"terminal_id": terminal} if terminal else {})}]}}})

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
            path = d / f"{sid}.jsonl"
            before = path.stat().st_mtime if path.exists() else 0
            with open(path, "a") as fh:
                fh.write(json.dumps(entry) + "\n")
            at = compact.ts_of(entry.get("timestamp")) or before      # a line without a time keeps the file's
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


def run(cfg, at, attached=False, idle=None):
    """idle: seconds since the last keyboard or mouse input (None: no reading)."""
    return compact.tick(cfg, now=at, attached=lambda s: attached, input_idle=lambda: idle)


def actions(env):
    return [e["action"] for e in env.log()]


def test_warm_idle_agent_gets_prepare_request_after_min_idle(env):
    cfg = env.config()
    env.agent()
    assert run(cfg, T0)[0]["action"] == "none"           # idle seen now, not yet 60 s
    row = run(cfg, T0 + 61)[0]
    assert (row["action"], row["phase"]) == ("prepare", "soft")
    text = env.prompts()[0]
    assert "READY-FOR-COMPACT id=" in text and env.default_state() in text and "mode=clear" in text
    assert run(cfg, T0 + 120)[0]["reason"].startswith("waiting for READY until")


def test_never_blocked_and_never_working_below_hard(env):
    cfg = env.config()
    for status, ctx in (("blocked", 900_000), ("working", 350_000)):
        env.agent(status=status, ctx=ctx, warm=False)
        run(cfg, T0)
        assert run(cfg, T0 + 3600)[0]["action"] == "none"
    assert env.prompts() == []
    assert actions(env) == ["skipped_blocked"]


def test_hard_while_working_queues_prepare_then_acts_on_a_short_idle(env):
    cfg = env.config()
    env.agent(status="working", ctx=700_000)
    row = run(cfg, T0)[0]
    assert (row["action"], row["reason"]) == ("prepare", "hard while working (queued)")
    assert len(env.prompts()) == 1 and "READY-FOR-COMPACT id=" in env.prompts()[0]
    assert run(cfg, T0 + 30)[0]["reason"] == "working; hard request open, acting at the next idle moment"
    assert len(env.prompts()) == 1                       # asked once
    env.ready(T0 + 40)
    env.agent(ctx=700_000, updated=T0 + 40)
    run(cfg, T0 + 45)                                    # idle seen now
    row = run(cfg, T0 + 56)[0]                           # 11 s idle: enough at hard with a request open
    assert row["action"] == "compact" and "READY mode=compact" in row["reason"]


def test_hard_idle_agent_is_asked_after_a_short_idle_not_the_long_min_idle(env):
    """At hard an idle agent waited the soft min_idle_seconds (3000 s) like at soft; an agent whose turns last
    seconds is never seen working, so it was never asked while every wake re-read its whole context (2026-10-18,
    app 505k idle at hard 250k). At hard the wait is HARD_IDLE_SECONDS."""
    cfg = env.config(min_idle_seconds=3000)
    env.agent(ctx=700_000)
    run(cfg, T0)
    assert run(cfg, T0 + compact.HARD_IDLE_SECONDS - 1)[0]["reason"] == \
        f"idle {compact.HARD_IDLE_SECONDS - 1} s < {compact.HARD_IDLE_SECONDS} s"
    row = run(cfg, T0 + compact.HARD_IDLE_SECONDS)[0]
    assert (row["action"], row["phase"]) == ("prepare", "hard")


def test_soft_idle_agent_still_waits_the_long_min_idle(env):
    cfg = env.config(min_idle_seconds=3000)
    env.agent(ctx=350_000)
    run(cfg, T0)
    assert run(cfg, T0 + 600)[0]["reason"] == "idle 600 s < 3000 s"


def test_min_idle_counts_from_last_turn(env):
    cfg = env.config()
    env.agent(updated=T0 + 50)
    run(cfg, T0)
    assert run(cfg, T0 + 61)[0]["action"] == "none"
    assert run(cfg, T0 + 111)[0]["action"] == "prepare"


def test_cooling_cache_asks_at_once(env):
    cfg = env.config(min_idle_seconds=1800)
    env.agent(left=500)                                  # 8 min left < prewarm 10 min
    row = run(cfg, T0)[0]
    assert (row["action"], row["reason"]) == ("prepare", "soft, cache cooling (prewarm)")


def test_a_ready_answer_is_acted_on_without_the_long_min_idle(env):
    """A long min_idle_seconds (3000) gated the READY answer too: the READY turn restarts idle and warms the cache,
    so the agent waited 50 min, the request expired and it was asked again — every 50 min, never cleared
    (2026-10-14, kb asked 4 times). Once an agent was asked, its answer is acted on after a short idle."""
    cfg = env.config(min_idle_seconds=3000)
    env.agent(left=500)
    assert run(cfg, T0)[0]["action"] == "prepare"
    env.ready(T0 + 20)
    env.agent(updated=T0 + 20, left=3600)                # the READY turn warmed the cache again
    run(cfg, T0 + 25)
    row = run(cfg, T0 + 40)[0]
    assert row["action"] == "compact" and "READY mode=compact" in row["reason"]
    assert len(env.prompts()) == 2                       # the prepare and the /compact, no second prepare


def test_skips_focused_pane_of_attached_session(env):
    cfg = env.config()
    env.agent(focused=True)
    run(cfg, T0, attached=True)
    assert run(cfg, T0 + 61, attached=True)[0]["reason"] == "focused pane in an attached session"
    assert run(cfg, T0 + 62, attached=False)[0]["action"] == "prepare"


def test_focused_pane_counts_only_while_someone_uses_the_computer(env):
    cfg = env.config(focus_idle_minutes=15)
    env.agent(focused=True)
    run(cfg, T0, attached=True, idle=60)
    assert run(cfg, T0 + 61, attached=True, idle=120)[0]["reason"] == "focused pane in an attached session"
    row = run(cfg, T0 + 70, attached=True, idle=15 * 60)[0]   # no input for 15 min: nobody is watching the pane
    assert row["action"] == "prepare"
    assert actions(env) == ["skipped_focused", "focus_away", "prepare"]
    assert env.log()[1]["reason"] == "focused pane in an attached session, no keyboard or mouse input for 15 min"


def test_focused_pane_without_an_input_reading_or_with_the_key_off_still_holds(env):
    for minutes, idle in ((15, None), (0, 3600)):
        cfg = env.config(focus_idle_minutes=minutes)
        env.agent(focused=True)
        run(cfg, T0, attached=True, idle=idle)
        assert run(cfg, T0 + 61, attached=True, idle=idle)[0]["reason"] == "focused pane in an attached session"
    assert env.prompts() == []


def test_hard_while_working_asks_a_focused_pane_nobody_watches(env):
    cfg = env.config(focus_idle_minutes=15)
    env.agent(status="working", ctx=700_000, focused=True)
    assert run(cfg, T0, attached=True, idle=60)[0]["reason"] == "working; focused pane in an attached session"
    row = run(cfg, T0 + 15, attached=True, idle=20 * 60)[0]
    assert (row["action"], row["reason"]) == ("prepare", "hard while working (queued)")
    assert actions(env) == ["skipped_focused", "focus_away", "prepare"]


def test_input_idle_reads_ioreg_by_its_full_path(monkeypatch):
    # The daemon's PATH (launchd) leaves out /usr/sbin, where ioreg lives.
    calls = []

    class Done:
        stdout = '  |   "HIDIdleTime" = 930000000000\n'
    monkeypatch.setattr(compact.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(compact.subprocess, "run", lambda argv, **kw: calls.append(argv) or Done())
    assert compact.input_idle_seconds() == 930.0 and calls[0][0] == "/usr/sbin/ioreg"
    monkeypatch.setattr(compact.platform, "system", lambda: "Linux")
    assert compact.input_idle_seconds() is None


def test_focused_pane_with_ready_waiting_says_so_once(env):
    cfg = env.config()
    env.agent(status="working", ctx=700_000)
    run(cfg, T0)                                         # prepare, queued
    ident = env.ready(T0 + 40, mode="clear")
    env.agent(ctx=700_000, updated=T0 + 40, focused=True)
    run(cfg, T0 + 45, attached=True)
    run(cfg, T0 + 60, attached=True)
    waits = [e for e in env.log() if e["action"] == "skipped_focused"]
    assert [e["reason"] for e in waits] == [
        "focused pane in an attached session",
        f"focused pane in an attached session; READY id={ident} mode=clear waiting"]
    assert [e["action"] for e in env.log()].count("skipped_focused") == 2


def test_focus_idle_minutes_validation(env, write_config):
    with pytest.raises(config.ConfigError, match="focus_idle_minutes"):
        env.config(focus_idle_minutes=-1)


def test_focused_pane_is_logged_once_per_focus(env):
    cfg = env.config()
    env.agent(focused=True)
    run(cfg, T0, attached=True)
    run(cfg, T0 + 61, attached=True)
    run(cfg, T0 + 90, attached=True)
    assert actions(env) == ["skipped_focused"]
    env.agent(focused=False)
    run(cfg, T0 + 100, attached=True)                    # prepare: focus left the pane
    env.agent(focused=True)
    run(cfg, T0 + 110, attached=True)
    assert actions(env) == ["skipped_focused", "prepare", "skipped_focused"]
    assert env.alarms_sent == []                         # soft: the log is enough


def test_focused_pane_growing_from_soft_to_hard_alarms_once(env):
    cfg = env.config()
    env.agent(focused=True)
    run(cfg, T0, attached=True)
    run(cfg, T0 + 61, attached=True)
    assert actions(env) == ["skipped_focused"] and env.alarms_sent == []
    env.agent(ctx=700_000, focused=True)
    run(cfg, T0 + 90, attached=True)
    run(cfg, T0 + 120, attached=True)
    assert actions(env) == ["skipped_focused", "skipped_focused"] and len(env.alarms_sent) == 1


def test_hard_while_working_does_not_ask_a_focused_pane(env):
    # The compact or clear after READY would wait for the focus to leave, with the agent told it is about to
    # be cleared; so the request waits for the focus too.
    cfg = env.config()
    env.agent(status="working", ctx=700_000, focused=True)
    row = run(cfg, T0, attached=True)[0]
    assert (row["action"], row["reason"]) == ("none", "working; focused pane in an attached session")
    assert env.prompts() == [] and actions(env) == ["skipped_focused"]
    assert len(env.alarms_sent) == 1 and "focused" in env.alarms_sent[0]   # hard: at once, to whoever can move it
    run(cfg, T0 + 15, attached=True)
    assert len(env.alarms_sent) == 1 and actions(env) == ["skipped_focused"]
    assert run(cfg, T0 + 30, attached=False)[0]["reason"] == "hard while working (queued)"


def test_ready_compact_sends_compact_with_focus(env):
    cfg = env.config(focus_template="keep {state_file}")
    env.agent()
    run(cfg, T0)
    run(cfg, T0 + 61)
    env.write_default_state(T0 + 70)
    env.ready(T0 + 75, "compact")
    row = run(cfg, T0 + 80)[0]
    assert row["action"] == "compact" and row["reason"] == "READY mode=compact"
    assert env.prompts()[-1] == f"/compact keep {env.default_state()}"


def test_ready_clear_clears_resumes_and_verifies(env):
    cfg = env.config()
    env.agent()
    run(cfg, T0)
    run(cfg, T0 + 61)
    env.write_default_state(T0 + 70)
    ident = env.ready(T0 + 75, "clear")
    assert run(cfg, T0 + 80)[0]["action"] == "clear"
    assert env.prompts()[-1] == "/clear"
    env.agent(sid="sid-2", ctx=40_000, updated=T0 + 85)       # the new conversation after /clear
    row = run(cfg, T0 + 90)[0]
    assert row["action"] == "resume"
    assert env.prompts()[-1].endswith(f"RESUMED id={ident} state={env.default_state()}")
    env.say(T0 + 95, f"RESUMED id={ident} state={env.default_state()}", sid="sid-2")
    env.agent(sid="sid-2", ctx=42_000, updated=T0 + 96)
    run(cfg, T0 + 100)
    last = env.log()[-1]
    assert (last["action"], last["ctx_before"], last["ctx_after"]) == ("cleared", 350_000, 42_000)


def test_a_name_lost_at_our_own_clear_is_given_back(env):
    cfg = env.config()
    env.agent()
    run(cfg, T0)
    run(cfg, T0 + 61)
    env.write_default_state(T0 + 70)
    env.ready(T0 + 75, "clear")
    assert run(cfg, T0 + 80)[0]["action"] == "clear"
    env.agent(sid="sid-2", ctx=40_000, updated=T0 + 85, name=None)     # Herdr dropped the name with the old conversation
    row = run(cfg, T0 + 90)[0]
    renames = [c["args"] for c in env.fake.calls() if c["args"][:2] == ["agent", "rename"]]
    assert renames == [["agent", "rename", "w1:p1", "reviewer"]]
    assert (row["agent"], row["action"]) == ("reviewer", "resume")
    assert [e["agent"] for e in env.log() if e["action"] == "name_restored"] == ["reviewer"]


def test_a_failed_name_restore_is_tried_again(env):
    cfg = env.config()
    env.agent()
    run(cfg, T0)
    run(cfg, T0 + 61)
    env.write_default_state(T0 + 70)
    env.ready(T0 + 75, "clear")
    run(cfg, T0 + 80)
    env.agent(sid="sid-2", ctx=40_000, updated=T0 + 85, name=None)
    env.fake.set({**env.fake.state(), "rename_fails": 1})
    run(cfg, T0 + 90)
    run(cfg, T0 + 95)
    assert [e["action"] for e in env.log() if e["action"].startswith("name_")] == ["name_restore_failed",
                                                                                  "name_restored"]
    assert env.fake.state()["sessions"]["s1"]["agents"][0]["name"] == "reviewer"


def test_a_name_gone_without_a_clear_of_ours_is_not_given_back(env):
    cfg = env.config()
    env.agent()
    run(cfg, T0)
    env.agent(name=None)                        # the same conversation, no /clear sent by the daemon
    run(cfg, T0 + 90)
    assert not [c for c in env.fake.calls() if c["args"][:2] == ["agent", "rename"]]


def test_a_pane_without_a_name_is_not_named_by_guess(env):
    cfg = env.config()
    env.agent(name=None)                        # no clear of ours: nothing says which name the pane had
    run(cfg, T0)
    env.agent(sid="sid-2", ctx=40_000, updated=T0 + 85, name=None)
    run(cfg, T0 + 90)
    assert not [c for c in env.fake.calls() if c["args"][:2] == ["agent", "rename"]]


def renames(env):
    return [c["args"] for c in env.fake.calls() if c["args"][:2] == ["agent", "rename"]]


def restarted(env, **kw):
    """The pane after a Herdr server restart: same pane id, a new terminal, no agent name."""
    env.agent(**{"name": None, "terminal": "term-2", **kw})


def test_a_name_lost_at_a_server_restart_is_given_back(env):
    cfg = env.config()
    env.agent()
    run(cfg, T0)
    restarted(env)
    row = run(cfg, T0 + 90)[0]
    assert renames(env) == [["agent", "rename", "w1:p1", "reviewer"]]
    assert row["agent"] == "reviewer"
    assert [(e["agent"], e["reason"]) for e in env.log() if e["action"] == "name_restored"] == [
        ("reviewer", "the pane had no agent name after a Herdr server restart")]


def test_a_name_taken_off_by_hand_stays_off_also_after_a_restart(env):
    cfg = env.config()
    env.agent()
    run(cfg, T0)
    env.agent(name=None)                        # the same terminal: somebody removed the name
    run(cfg, T0 + 30)
    restarted(env)
    run(cfg, T0 + 90)
    assert not renames(env)


@pytest.mark.parametrize("meanwhile", ["", "sid-2"])
def test_a_restart_waits_for_the_pane_s_own_conversation(env, meanwhile):
    cfg = env.config()
    env.agent()
    run(cfg, T0)
    restarted(env, sid=meanwhile, record=False)     # not known yet, or somebody else's
    run(cfg, T0 + 30)
    assert not renames(env)
    restarted(env)
    run(cfg, T0 + 60)
    assert renames(env) == [["agent", "rename", "w1:p1", "reviewer"]]


@pytest.mark.parametrize("after", ["sid-1", "sid-9"])
def test_either_of_the_conversation_s_two_ids_identifies_it(env, after):
    cfg = env.config()
    env.agent(conversation_id="sid-9")          # Herdr says sid-1, the record says sid-9
    run(cfg, T0)
    restarted(env, sid=after)
    run(cfg, T0 + 90)
    assert renames(env) == [["agent", "rename", "w1:p1", "reviewer"]]


def test_without_a_terminal_id_nothing_is_renamed(env):
    cfg = env.config()
    env.agent(terminal=None)
    run(cfg, T0)
    env.agent(name=None, terminal=None)
    run(cfg, T0 + 90)
    assert not renames(env)


def test_a_refused_restart_rename_is_logged_once_and_tried_again(env):
    cfg = env.config()
    env.agent()
    run(cfg, T0)
    restarted(env)
    env.fake.set({**env.fake.state(), "rename_fails": 2})       # e.g. another pane holds the name
    for later in (30, 60, 90):
        run(cfg, T0 + later)
    assert [e["action"] for e in env.log() if e["action"].startswith("name_")] == ["name_restore_failed",
                                                                                  "name_restored"]


@pytest.mark.parametrize("how", ["dry_run", "exclude", "disabled", "halt"])
def test_no_restart_rename_when_the_daemon_must_not_act(env, how):
    extra = '[[compact.rule]]\nagents = ["reviewer"]\nexclude = true' if how == "exclude" else ""
    keys = {"dry_run": {"dry_run": True}, "disabled": {"enabled": False}}.get(how, {})
    cfg = env.config(extra=extra, **keys)
    env.agent()
    run(cfg, T0)
    if how == "halt":
        os.makedirs(os.path.dirname(cfg.compact["halt_file"]), exist_ok=True)
        open(cfg.compact["halt_file"], "w").close()
    restarted(env)
    run(cfg, T0 + 90)
    assert not renames(env)


def test_a_pane_keeps_its_earlier_conversations(env):
    cfg = env.config()
    env.agent()
    run(cfg, T0)
    env.agent(sid="sid-2", ctx=40_000, updated=T0 + 85)       # a /clear the daemon did not send
    run(cfg, T0 + 90)
    env.agent(sid="sid-3", ctx=40_000, updated=T0 + 95)
    run(cfg, T0 + 100)
    e = compact.read_state()["s1/w1:p1"]
    assert (e["sid"], e["past_sids"]) == ("sid-3", ["sid-1", "sid-2"])
    env.agent(sid="sid-1", ctx=40_000, updated=T0 + 105)      # a /resume back to the first one: listed once
    run(cfg, T0 + 110)
    e = compact.read_state()["s1/w1:p1"]
    assert (e["sid"], e["past_sids"]) == ("sid-1", ["sid-2", "sid-3"])


def test_ready_clear_with_stale_state_or_wrong_path_compacts(env):
    cfg = env.config()
    env.agent()
    run(cfg, T0)
    run(cfg, T0 + 61)
    env.write_default_state(T0 - 3600)                  # not written after the request
    env.ready(T0 + 75, "clear")
    row = run(cfg, T0 + 80)[0]
    assert row["action"] == "compact" and "not written after the request" in row["reason"]


def test_ready_clear_refused_by_allow_clear(env):
    cfg = env.config(allow_clear=False)
    env.agent()
    run(cfg, T0)
    run(cfg, T0 + 61)
    env.write_default_state(T0 + 70)
    env.ready(T0 + 75, "clear")
    row = run(cfg, T0 + 80)[0]
    assert row["action"] == "compact" and "allow_clear = false" in row["reason"]


def test_old_marker_with_another_id_does_not_count(env):
    cfg = env.config()
    env.agent()
    env.say(T0 - 10, "READY-FOR-COMPACT id=abcdef mode=clear state=/tmp/x")
    run(cfg, T0)
    run(cfg, T0 + 61)
    assert run(cfg, T0 + 80)[0]["reason"].startswith("waiting for READY")


def test_hard_on_cold_cache_compacts_at_once(env):
    cfg = env.config()
    env.agent(ctx=600_000, warm=False)
    run(cfg, T0)
    row = run(cfg, T0 + 61)[0]
    assert row["action"] == "compact" and "cache cold, no prepare turn" in row["reason"]


def test_hard_without_ready_compacts_after_timeout(env):
    cfg = env.config(prepare_timeout_minutes=15)
    env.agent(ctx=600_000)
    run(cfg, T0)
    assert run(cfg, T0 + 61)[0]["action"] == "prepare"
    assert run(cfg, T0 + 600)[0]["reason"].startswith("waiting for READY")
    row = run(cfg, T0 + 61 + 15 * 60 + 1)[0]
    assert row["action"] == "compact" and "no READY within 15 min" in row["reason"]


def test_hard_compacts_when_cache_goes_cold_while_waiting(env):
    cfg = env.config()
    env.agent(ctx=600_000)
    run(cfg, T0)
    run(cfg, T0 + 61)
    env.agent(ctx=600_000, warm=False)
    row = run(cfg, T0 + 120)[0]
    assert row["action"] == "compact" and "went cold" in row["reason"]


def test_soft_without_ready_waits_then_asks_again(env):
    cfg = env.config(prepare_timeout_minutes=15, cooldown_minutes=30)
    env.agent()
    run(cfg, T0)
    run(cfg, T0 + 61)
    assert run(cfg, T0 + 61 + 16 * 60)[0]["reason"].startswith("no READY; asking again after")
    assert run(cfg, T0 + 61 + 31 * 60)[0]["action"] == "prepare"


def test_soft_waits_for_a_warm_cache(env):
    cfg = env.config()
    env.agent(warm=False)
    run(cfg, T0)
    assert run(cfg, T0 + 61)[0]["reason"] == "soft waits for a warm cache"
    assert env.prompts() == []


def test_state_changed_just_before_sending(env, monkeypatch):
    cfg = env.config()
    env.agent()
    run(cfg, T0)
    real = compact.herdr.result

    def result(session, *args, **kw):
        r = real(session, *args, **kw)
        if args[:2] == ("agent", "get"):
            r["agent"] = dict(r["agent"], state_change_seq=2)    # changed between `agent list` and the send
        return r
    monkeypatch.setattr(compact.herdr, "result", result)
    row = run(cfg, T0 + 61)[0]
    assert (row["action"], row["reason"]) == ("none", "agent changed state just before sending")
    assert env.prompts() == []


def test_halt_file_and_disabled_stop_acting(env):
    cfg = env.config()
    env.agent(ctx=900_000, warm=False)
    run(cfg, T0)
    os.makedirs(os.path.dirname(cfg.compact["halt_file"]), exist_ok=True)
    open(cfg.compact["halt_file"], "w").close()
    assert run(cfg, T0 + 61)[0]["reason"] == "halted"
    os.remove(cfg.compact["halt_file"])
    cfg = env.config(enabled=False)
    assert run(cfg, T0 + 62)[0]["reason"] == "halted"
    assert env.prompts() == []
    assert actions(env) == ["halted"]


def test_dry_run_logs_and_sends_nothing(env):
    cfg = env.config(dry_run=True, prepare_timeout_minutes=15)
    env.agent(ctx=600_000)
    run(cfg, T0)
    assert run(cfg, T0 + 61)[0]["action"] == "would_prepare"
    assert run(cfg, T0 + 61 + 15 * 60 + 1)[0]["action"] == "would_compact"
    assert run(cfg, T0 + 61 + 16 * 60)[0]["reason"].startswith("cooldown until")
    assert env.prompts() == []
    assert actions(env) == ["would_prepare", "would_compact"]


def test_verified_by_transcript(env):
    cfg = env.config()
    env.agent(ctx=600_000, warm=False)
    run(cfg, T0)
    run(cfg, T0 + 61)
    assert run(cfg, T0 + 90)[0]["reason"] == "compact in flight, waiting for proof"
    env.boundary(T0 + 100, pre=600_000)
    row = run(cfg, T0 + 120)[0]
    assert row["ctx"] == 15_000 and row["phase"] == "-"     # verified size until the record catches up
    assert row["ctx_source"] == "verified"
    last = env.log()[-1]
    assert (last["action"], last["ctx_before"], last["ctx_after"]) == ("verified", 600_000, 15_000)


def test_boundary_without_post_tokens_holds_off(env):
    cfg = env.config()
    env.agent(ctx=600_000, warm=False)
    env.transcript({"type": "system", "subtype": "compact_boundary", "timestamp": iso(T0 + 600),
                    "compactMetadata": {"preTokens": 600_000}})
    row = run(cfg, T0 + 610)[0]
    assert (row["ctx"], row["ctx_source"], row["reason"]) == (None, "transcript", "post-compact size unknown")
    assert env.prompts() == []


def test_no_proof_alarms_once_and_never_retries(env):
    cfg = env.config()
    env.agent(ctx=600_000, warm=False)
    run(cfg, T0)
    run(cfg, T0 + 61)
    run(cfg, T0 + 61 + 601)
    assert actions(env) == ["compact", "alarm"]
    assert len(env.alarms_sent) == 1 and "hk compact reset reviewer" in env.alarms_sent[0]
    assert "reset" in run(cfg, T0 + 61 + 3 * 3600)[0]["reason"]
    assert env.prompts() == ["/compact"]
    compact.reset(cfg, "reviewer")
    assert run(cfg, T0 + 61 + 3 * 3600 + 1)[0]["action"] == "compact"


def test_clear_without_resumed_alarms(env):
    cfg = env.config()
    env.agent()
    run(cfg, T0)
    run(cfg, T0 + 61)
    env.write_default_state(T0 + 70)
    env.ready(T0 + 75, "clear")
    run(cfg, T0 + 80)
    env.agent(sid="sid-2", ctx=40_000, updated=T0 + 85)
    run(cfg, T0 + 90)
    run(cfg, T0 + 80 + 601)
    assert actions(env)[-1] == "alarm" and "/clear + resume not confirmed" in env.log()[-1]["reason"]


def test_one_compact_in_flight_at_a_time(env, fake_herdr):
    cfg = env.config()
    env.agent(ctx=600_000, warm=False)
    st = fake_herdr.state()
    st["sessions"]["s1"]["agents"].append(dict(st["sessions"]["s1"]["agents"][0], name="main", pane_id="w1:p2"))
    fake_herdr.set(st)
    run(cfg, T0)
    rows = run(cfg, T0 + 61)
    assert [r["action"] for r in rows] == ["compact", "none"]
    assert rows[1]["reason"] == "another compact in flight"


def test_rules_cascade_validation_and_old_template_name(write_config, home):
    write_config('''
[compact]
soft_threshold = "50%"
window_tokens = 1000000
state_request_template = "old {state_file}"
[[compact.rule]]
agents = ["app-*"]
soft_threshold = 300000
min_idle_seconds = 60
[[compact.rule]]
agents = ["app-main"]
sessions = ["team-b"]
state_file = "~/h-*.md"
''')
    st = config.load().compact
    r = compact.rule_for(st, "team-b", "app-main")
    assert (r["soft"], r["hard"], r["min_idle_seconds"], r["state_file"]) == (300_000, 800_000, 60, "~/h-*.md")
    assert r["prepare_template"] == "old {state_file}"
    assert compact.rule_for(st, "team-a", "app-main")["state_file"] == ""
    assert compact.rule_for(st, "team-b", "api")["soft"] == 500_000
    write_config('''
[compact]
soft_threshold = "abc"
focus_template = "{nope}"
bogus = 1
[[compact.rule]]
interval = 5
''')
    with pytest.raises(config.ConfigError) as e:
        config.load()
    text = str(e.value)
    assert "soft_threshold" in text and "focus_template" in text and "bogus" in text and "interval" in text


def test_no_second_compact_before_the_context_grows(env):
    cfg = env.config(cooldown_minutes=5)
    env.agent(ctx=600_000, warm=False)
    run(cfg, T0)
    run(cfg, T0 + 61)
    env.boundary(T0 + 100, pre=600_000, post=320_000)       # the base is above the soft threshold
    run(cfg, T0 + 120)
    env.agent(ctx=330_000, updated=T0 + 400)
    assert run(cfg, T0 + 1000)[0]["reason"] == "grown too little since the last compact"
    env.agent(ctx=400_000, updated=T0 + 1100)
    assert run(cfg, T0 + 1200)[0]["action"] == "prepare"


def compacted_with_base(env, base, **rule):
    """An agent after one compact whose summary is 30k and whose first turn after it is `base` tokens (None: no
    turn yet). Soft 300k, hard 500k, so a soft compact waits for 75k of growth."""
    cfg = env.config(cooldown_minutes=5, **rule)
    env.agent(ctx=600_000, warm=False)
    run(cfg, T0)
    run(cfg, T0 + 61)
    env.boundary(T0 + 100, pre=600_000, post=30_000)
    if base:
        env.turn(T0 + 110, ctx=base)
    run(cfg, T0 + 120)
    return cfg


def row_at_ctx(env, cfg, ctx):
    env.agent(ctx=ctx, updated=T0 + 400)
    return run(cfg, T0 + 1000)[0]


def test_without_first_turn_base_the_summary_size_is_the_base(env):
    cfg = compacted_with_base(env, 350_000)
    assert row_at_ctx(env, cfg, 360_000)["action"] == "prepare"


def test_first_turn_base_holds_a_soft_compact_until_real_growth(env):
    cfg = compacted_with_base(env, 350_000, first_turn_base=True)
    assert row_at_ctx(env, cfg, 360_000)["reason"] == "grown too little since the last compact"


def test_first_turn_base_compacts_after_growth_by_the_margin(env):
    cfg = compacted_with_base(env, 350_000, first_turn_base=True)
    assert row_at_ctx(env, cfg, 430_000)["action"] == "prepare"


def test_first_turn_base_without_a_turn_after_the_compact_behaves_as_before(env):
    cfg = compacted_with_base(env, None, first_turn_base=True)
    assert row_at_ctx(env, cfg, 360_000)["action"] == "prepare"


def test_first_turn_base_never_holds_a_hard_compact(env):
    cfg = compacted_with_base(env, 450_000, first_turn_base=True)
    assert row_at_ctx(env, cfg, 510_000)["action"] == "prepare"


def test_first_turn_base_is_the_first_main_thread_turn_not_a_later_or_side_one(env):
    cfg = env.config(cooldown_minutes=5, first_turn_base=True)
    env.agent(ctx=600_000, warm=False)
    run(cfg, T0)
    run(cfg, T0 + 61)
    env.boundary(T0 + 100, pre=600_000, post=30_000)
    env.transcript({"type": "assistant", "isSidechain": True, "timestamp": iso(T0 + 105),
                    "message": {"usage": {"input_tokens": 20_000}, "content": []}})
    env.turn(T0 + 110, ctx=350_000)
    env.turn(T0 + 115, ctx=430_000)         # the work since: it must not move the base
    run(cfg, T0 + 120)
    assert row_at_ctx(env, cfg, 430_000)["action"] == "prepare"


def test_first_turn_base_outlives_the_transcript_tail(env, monkeypatch):
    cfg = compacted_with_base(env, 350_000, first_turn_base=True)
    assert row_at_ctx(env, cfg, 360_000)["reason"] == "grown too little since the last compact"
    env.turn(T0 + 1100, ctx=380_000)
    monkeypatch.setattr(compact, "TAIL_BYTES", 400)         # the boundary and the first turn are out of the tail
    env.agent(ctx=380_000, updated=T0 + 1150)
    assert run(cfg, T0 + 1200)[0]["reason"] == "grown too little since the last compact"


def use_result(env, at, text, tool_use_id="toolu_1"):
    env.transcript({"type": "user", "timestamp": iso(at),
                    "message": {"content": [{"type": "tool_result", "tool_use_id": tool_use_id, "content": text}]}})


def note(env, at, task_id, status="completed", tool_use_id="toolu_1"):
    env.transcript({"type": "user", "timestamp": iso(at), "message": {"content":
                    f"<task-notification>\n<task-id>{task_id}</task-id>\n<tool-use-id>{tool_use_id}</tool-use-id>\n"
                    f"<status>{status}</status>\n</task-notification>"}})


def test_background_tasks_count_as_busy_until_their_notification(env):
    cfg = env.config()
    env.agent()                                          # soft waits for background work
    use_result(env, T0 - 30, "Command running in background with ID: bki52gsof. Output is being written to: /tmp/x")
    use_result(env, T0 - 20, "Async agent launched successfully.\nagentId: a7d5a8b786eaae76c (internal ID)", "toolu_2")
    run(cfg, T0)
    row = run(cfg, T0 + 61)[0]
    assert row["reason"] == "background: shell bki52gsof, subagent a7d5a8b786eaae76c"
    note(env, T0 + 70, "bki52gsof")
    note(env, T0 + 71, "a7d5a8b786eaae76c", tool_use_id="toolu_2")
    assert run(cfg, T0 + 80)[0]["action"] == "prepare"


def test_monitor_counts_until_it_expires_and_old_tasks_go_stale(env):
    cfg = env.config(busy_max_minutes=120)
    env.agent(left=10_000)
    use_result(env, T0, "Monitor started (task bc27m8y2w, expires in 30m unless the source ends first)")
    run(cfg, T0)
    assert run(cfg, T0 + 61)[0]["reason"] == "background: monitor bc27m8y2w"
    assert run(cfg, T0 + 31 * 60)[0]["action"] == "prepare"
    cfg = env.config(busy_max_minutes=60)
    compact.reset(cfg, "all")
    use_result(env, T0 + 100, "Command running in background with ID: bforever1. Output", "toolu_9")
    env.agent(left=10_000)
    row = run(cfg, T0 + 100 + 61 * 60)[0]
    assert row["action"] == "prepare"
    assert "background_stale" in actions(env)


def test_hard_does_not_wait_for_background_work(env):
    cfg = env.config()
    env.agent(ctx=600_000, warm=False)
    use_result(env, T0 - 20, "Async agent launched successfully.\nagentId: a7d5a8b786eaae76c (internal ID)", "toolu_2")
    run(cfg, T0)
    assert run(cfg, T0 + 61)[0]["action"] == "compact"


def test_ended_turn_with_background_subagents_counts_as_idle(env):
    cfg = env.config()
    env.agent(status="working", ctx=600_000, warm=False)
    env.transcript({"type": "assistant", "timestamp": iso(T0 - 30),
                    "message": {"stop_reason": "end_turn", "content": [{"type": "text", "text": "czekam"}]}})
    env.transcript({"type": "system", "subtype": "turn_duration", "timestamp": iso(T0 - 29)})
    env.transcript({"type": "assistant", "isSidechain": True, "timestamp": iso(T0 - 10),
                    "message": {"stop_reason": "tool_use", "content": []}})
    row = run(cfg, T0 + 40)[0]                           # 69 s since the turn ended
    assert row["status"] == "idle (background)" and row["action"] == "compact"
    assert env.prompts()[-1].startswith("/compact")


def test_open_turn_while_working_is_not_idle(env):
    cfg = env.config()
    env.agent(status="working", ctx=350_000)
    env.transcript({"type": "user", "timestamp": iso(T0 - 5), "message": {"content": "zadanie"}})
    assert run(cfg, T0 + 600)[0]["reason"] == "working"


def test_defer_marker_waits_then_limits_to_two(env):
    cfg = env.config(prepare_timeout_minutes=15, cooldown_minutes=1)
    env.agent(ctx=600_000)
    run(cfg, T0)
    t = T0 + 61
    for _ in (1, 2):
        env.agent(ctx=600_000, left=t - T0 + 3000, updated=t - 600)   # keep the cache warm on the test clock
        assert run(cfg, t)[0]["action"] == "prepare"
        ident = env.log()[-1]["text"].split("READY-FOR-COMPACT id=")[1].split()[0]
        env.say(t + 5, f"DEFER-COMPACT id={ident} for=90 reason=deploy")
        row = run(cfg, t + 10)[0]
        assert row["action"] == "deferred"                    # capped at 45 min
        assert run(cfg, t + 44 * 60)[0]["reason"].startswith("deferred by the agent until")
        t += 46 * 60
    env.agent(ctx=600_000, left=t - T0 + 3000, updated=t - 600)
    assert run(cfg, t)[0]["action"] == "prepare"
    ident = env.log()[-1]["text"].split("READY-FOR-COMPACT id=")[1].split()[0]
    env.say(t + 5, f"DEFER-COMPACT id={ident} for=10 reason=deploy")
    run(cfg, t + 10)
    assert "defer_refused" in actions(env)
    assert run(cfg, t + 15 * 60 + 1)[0]["action"] == "compact"


def test_hold_from_the_pane_and_release(env, monkeypatch, home, capsys):
    cfg = env.config()
    env.agent(ctx=900_000, warm=False)
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", "s1")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")
    with pytest.raises(SystemExit):
        compact.hold("90m", "deploy")
    compact.hold("30m", "deploy")
    run(cfg, T0)
    data = compact.holds()
    data["s1/w1:p1"].update(until=T0 + 1800, at=T0, chain=T0)  # the test clock, not the wall clock
    compact.holds_path().write_text(json.dumps(data))
    assert run(cfg, T0 + 61)[0]["reason"].startswith("held until")
    assert run(cfg, T0 + 1801)[0]["action"] == "compact"
    compact.hold(None, None, release=True)
    assert compact.holds() == {}
    compact.hold("30m", "deploy")                            # the agent's own hold…
    monkeypatch.setenv("HERDR_PANE_ID", "w9:p1")             # …and HQ's, placed from its pane
    compact.hold("20m", "hq", agent="reviewer")
    assert sorted(compact.holds()) == ["s1/w1:p1", "s1/w1:p1@w9:p1"]
    with pytest.raises(SystemExit):
        compact.hold("20m", "hq", agent="nobody")
    compact.hold(None, None, release=True, agent="reviewer")       # HQ releases only its own
    assert compact.hold_for("s1/w1:p1", time.time())["reason"] == "deploy"


def test_hard_ignores_foreign_holds_and_own_holds_renewed_past_the_limit(env, monkeypatch):
    now = time.time()
    compact.holds_path().parent.mkdir(parents=True, exist_ok=True)
    compact.holds_path().write_text(json.dumps({"s1/w1:p1@w9:p1": {"until": now + 600, "reason": "hq", "at": now}}))
    assert compact.hold_for("s1/w1:p1", now)["reason"] == "hq"
    assert compact.hold_for("s1/w1:p1", now, "hard") is None
    compact.holds_path().write_text(json.dumps({"s1/w1:p1": {"until": now + 600, "reason": "deploy", "at": now - 300,
                                                             "chain": now - 3700}}))
    assert compact.hold_for("s1/w1:p1", now)["reason"] == "deploy"
    assert compact.hold_for("s1/w1:p1", now, "hard") is None    # renewed in a row for over 60 min



def test_record_found_by_pane_after_clear(env, home):
    """context-steward keeps the record under the process's first id; Herdr shows the new conversation's."""
    cfg = env.config()
    env.agent(ctx=600_000, warm=False, sid="old-id", herdr={"session": "s1", "pane": "w1:p1"})
    st = env.fake.state()
    st["sessions"]["s1"]["agents"][0]["agent_session"]["value"] = "new-id"
    env.fake.set(st)
    run(cfg, T0)
    row = run(cfg, T0 + 61)[0]
    assert (row["ctx"], row["action"]) == (600_000, "compact")


def test_record_ended_at_clear_but_still_written_counts_as_live(env, home):
    cfg = env.config()
    env.agent(ctx=600_000, warm=False, sid="old-id", herdr={"session": "s1", "pane": "w1:p1"},
              ended_at=iso(T0 - 900))                       # updated_at is T0 - 600: written after the "end"
    st = env.fake.state()
    st["sessions"]["s1"]["agents"][0]["agent_session"]["value"] = "new-id"
    env.fake.set(st)
    run(cfg, T0)
    assert run(cfg, T0 + 61)[0]["action"] == "compact"
    (home / "records" / "old-id.json").unlink()     # a live record of the pane would win (nested run, find_record)
    env.agent(ctx=600_000, warm=False, ended_at=iso(T0 - 100))   # really ended
    assert run(cfg, T0 + 4000)[0]["reason"] == "record ended"


def test_nested_run_id_does_not_hide_the_live_pane_record(env):
    """A nested `claude -p` in the pane: Herdr reports its id; its record ended, names no pane, and its transcript
    holds a small, newer turn. The daemon sizes and acts on the pane's live record and transcript."""
    cfg = env.config()
    env.agent(ctx=600_000, warm=False, sid="real-id", session_id="real-id", herdr={"session": "s1", "pane": "w1:p1"})
    env.agent(ctx=5_500, warm=False, sid="nested-id", session_id="nested-id", updated=T0 - 3600,
              ended_at=iso(T0 - 3600))
    env.turn(T0 - 300, ctx=5_500, sid="nested-id")
    run(cfg, T0)
    row = run(cfg, T0 + 61)[0]
    assert (row["ctx"], row["action"]) == (600_000, "compact")
    assert env.log()[-1]["claude_session"] == "real-id"


def test_nested_run_ending_mid_turn_does_not_flip_the_agent(env):
    """The child's ended record is newer than the parent's while the parent's turn goes on: the parent's record
    and id hold across ticks, and the daemon's state for the pane is not reset."""
    cfg = env.config()
    env.agent(status="working", ctx=600_000, warm=False, sid="parent-id", session_id="parent-id",
              updated=T0 - 300, herdr={"session": "s1", "pane": "w1:p1"})
    run(cfg, T0)
    with compact.state() as data:
        data["s1/w1:p1"]["marker"] = "kept"         # reset of the pane's state would drop it
    env.agent(status="working", ctx=5_500, warm=False, sid="child-id", session_id="child-id",
              updated=T0 + 10, ended_at=iso(T0 + 10))
    for at in (T0 + 20, T0 + 40):
        row = run(cfg, at)[0]
        assert row["ctx"] == 600_000
        e = compact.read_state()["s1/w1:p1"]
        assert (e["sid"], e.get("marker")) == ("parent-id", "kept")


def test_nested_run_with_unknown_conversation_takes_no_action(env):
    """The pane's record replaced a nested run's, names no `conversation_id`, and the transcript of its
    `session_id` stopped long before the record (the conversation went on under a new id after /clear): the
    daemon does nothing for the agent and keeps its state; a fresh transcript lets it act again."""
    cfg = env.config()
    env.agent(ctx=600_000, warm=False, sid="real-id", session_id="real-id", herdr={"session": "s1", "pane": "w1:p1"})
    env.agent(ctx=5_500, warm=False, sid="nested-id", session_id="nested-id", updated=T0 - 3600,
              ended_at=iso(T0 - 3600))
    env.turn(T0 - 2 * 86400, ctx=307_000, sid="real-id")    # the transcript the record's process started with
    run(cfg, T0)
    with compact.state() as data:
        data["s1/w1:p1"]["marker"] = "kept"
    for at in (T0 + 61, T0 + 400, T0 + 4000):
        row = run(cfg, at)[0]
        assert (row["action"], row["reason"], row["ctx"]) == ("none", compact.NESTED_UNKNOWN, 600_000)
        e = compact.read_state()["s1/w1:p1"]
        assert (e["sid"], e.get("marker"), e["next"]) == ("real-id", "kept", compact.NESTED_UNKNOWN)
    assert env.prompts() == [] and env.log() == []
    env.turn(T0 - 650, ctx=600_000, sid="real-id")           # the transcript is the live conversation after all
    assert run(cfg, T0 + 4100)[0]["reason"] == "idle 0 s < 60 s"   # idle is counted afresh
    assert run(cfg, T0 + 4161)[0]["action"] == "compact"
    assert compact.read_state()["s1/w1:p1"].get("marker") == "kept"


def test_nested_run_uses_the_records_conversation_id(env):
    """With `conversation_id` the daemon reads that conversation's transcript and acts under its id."""
    cfg = env.config()
    env.agent(ctx=600_000, warm=False, sid="real-id", session_id="real-id", conversation_id="conv-id",
              herdr={"session": "s1", "pane": "w1:p1"})
    env.agent(ctx=5_500, warm=False, sid="nested-id", session_id="nested-id", updated=T0 - 3600,
              ended_at=iso(T0 - 3600))
    env.turn(T0 - 2 * 86400, ctx=307_000, sid="real-id")    # old: not the conversation any more
    env.turn(T0 - 650, ctx=600_000, sid="conv-id")
    run(cfg, T0)
    row = run(cfg, T0 + 61)[0]
    assert (row["ctx"], row["action"]) == (600_000, "compact")
    assert env.log()[-1]["claude_session"] == "conv-id"
    assert compact.read_state()["s1/w1:p1"]["sid"] == "conv-id"


def test_conversation_id_on_the_normal_path(env):
    """Equal to Herdr's id nothing changes; a record that names a newer conversation is read under that id."""
    cfg = env.config()
    env.agent(ctx=600_000, warm=False, sid="cur-id", session_id="cur-id", conversation_id="cur-id",
              herdr={"session": "s1", "pane": "w1:p1"})
    run(cfg, T0)
    assert run(cfg, T0 + 61)[0]["action"] == "compact"
    assert env.log()[-1]["claude_session"] == "cur-id"
    assert compact.read_state()["s1/w1:p1"]["sid"] == "cur-id"
    with compact.state() as data:
        data.clear()
    env.agent(ctx=600_000, warm=False, sid="cur-id", session_id="cur-id", conversation_id="next-id",
              herdr={"session": "s1", "pane": "w1:p1"})
    run(cfg, T0 + 100)
    assert run(cfg, T0 + 161)[0]["action"] == "compact"
    assert env.log()[-1]["claude_session"] == "next-id"


def test_clear_before_the_writer_names_the_new_conversation(env):
    """After /clear Herdr reports the new id at once while the record still carries the old conversation_id:
    the newer transcript decides, and the writer catching up does not reset the daemon's state again."""
    cfg = env.config()
    env.agent(ctx=200_000, sid="start-id", session_id="start-id", conversation_id="start-id",
              herdr={"session": "s1", "pane": "w1:p1"})
    env.turn(T0 - 700, ctx=200_000, sid="start-id")
    run(cfg, T0)
    assert compact.read_state()["s1/w1:p1"]["sid"] == "start-id"
    env.agent(sid="new-id", record=False)                    # /clear: Herdr's new id, no record under it
    env.turn(T0 + 100, ctx=30_000, sid="new-id")
    run(cfg, T0 + 120)
    with compact.state() as data:
        assert data["s1/w1:p1"]["sid"] == "new-id"
        data["s1/w1:p1"]["marker"] = "kept"
    env.agent(ctx=30_000, sid="start-id", session_id="start-id", conversation_id="new-id", updated=T0 + 130,
              herdr={"session": "s1", "pane": "w1:p1"})      # the writer catches up
    env.agent(sid="new-id", record=False)
    run(cfg, T0 + 200)
    e = compact.read_state()["s1/w1:p1"]
    assert (e["sid"], e.get("marker")) == ("new-id", "kept")


def test_old_pane_record_does_not_replace_an_ended_id_record(env):
    cfg = env.config()
    env.agent(ctx=600_000, warm=False, sid="old-id", session_id="old-id", herdr={"session": "s1", "pane": "w1:p1"},
              updated=T0 - 7 * 3600)
    env.agent(ctx=600_000, warm=False, sid="cur-id", session_id="cur-id", updated=T0 - 60, ended_at=iso(T0 - 60))
    assert run(cfg, T0)[0]["reason"] == "record ended"
    assert compact.read_state()["s1/w1:p1"]["sid"] == "cur-id"


def test_running_background_subagent_turns_clear_into_compact(env):
    cfg = env.config(allow_clear=True)
    env.agent(status="working", ctx=600_000)
    use_result(env, T0 - 20, "Async agent launched successfully.\nagentId: a7d5a8b786eaae76c (internal ID)", "toolu_2")
    assert run(cfg, T0)[0]["action"] == "prepare"
    env.write_default_state(T0 + 30)
    env.ready(T0 + 30, mode="clear")
    env.transcript({"type": "system", "subtype": "turn_duration", "timestamp": iso(T0 + 31)})
    row = run(cfg, T0 + 50)[0]
    assert row["action"] == "compact" and "would die on /clear" in row["reason"]


def test_watchdog_sees_a_silent_or_failing_daemon_and_alarms_once(env, capsys):
    cfg = env.config(interval=15)
    assert "no heartbeat" in compact.watchdog_problem(cfg)
    compact.heartbeat(True)
    assert compact.watchdog_problem(cfg) == ""
    assert "silent since" in compact.watchdog_problem(cfg, now=time.time() + 400)
    compact.heartbeat(False, "config error: bad key")
    assert compact.watchdog_problem(cfg) == ""                       # failing for less than 5 min
    compact.heartbeat(False, "config error: bad key")              # still failing: failing_since is kept
    hb = json.loads(compact.heartbeat_path().read_text())
    hb["failing_since"] -= 400
    compact.heartbeat_path().write_text(json.dumps(hb))
    compact.heartbeat(False, "config error: bad key")
    assert "not acting since" in compact.watchdog_problem(cfg)
    assert compact.watchdog(cfg) == 1 and compact.watchdog(cfg) == 1
    assert len(env.alarms_sent) == 1 and "config error: bad key" in env.alarms_sent[0]
    hb = json.loads(compact.heartbeat_path().read_text())
    hb["failing_since"] -= 3600                                      # another HH:MM, same kind: no new alarm
    compact.heartbeat_path().write_text(json.dumps(hb))
    assert compact.watchdog(cfg) == 1 and len(env.alarms_sent) == 1
    assert not list(compact.heartbeat_path().parent.glob(".*.tmp"))
    compact.heartbeat(True)
    assert compact.watchdog(cfg) == 0
    assert [e["action"] for e in env.log()] == ["watchdog_alarm", "watchdog_ok"]
    compact.halt(True)
    compact.heartbeat_path().unlink()
    assert compact.watchdog_problem(cfg) == ""                       # halted on purpose


def test_proc_guard_alarms_once_above_80_percent_of_the_process_limit_and_logs_recovery(env):
    """2026-10-21: a runaway `op` recursion took the user to kern.maxprocperuid and fork failed in every pane. The
    daemon checks every tick; 80% leaves room to act before nothing can start."""
    env.config(interval=15)
    counts = iter([7000, 8600, 9000, 1200, 1200])
    for _ in range(5):
        compact.proc_guard(count=lambda: next(counts), limit=lambda: 10666)
    assert len(env.alarms_sent) == 1 and "8600/10666" in env.alarms_sent[0]
    assert [e["action"] for e in env.log()] == ["proc_alarm", "proc_ok"]


def test_proc_guard_never_raises_and_skips_an_unknown_limit(env):
    env.config(interval=15)
    def boom():
        raise OSError("fork: Resource temporarily unavailable")
    compact.proc_guard(count=boom, limit=lambda: 10666)
    compact.proc_guard(count=lambda: 9999, limit=lambda: None)
    assert env.alarms_sent == [] and env.log() == []


def test_proc_count_and_limit_read_this_host():
    n, lim = compact.user_proc_count(), compact.user_proc_limit()
    assert n >= 1 and (lim is None or lim > n)


def test_service_root_from_the_installed_plist_and_release_tag_check(env, monkeypatch, home):
    monkeypatch.setattr(compact.platform, "system", lambda: "Darwin")
    assert compact.service_root() is None
    root = home / ".local" / "share" / "herdr-kit" / "releases" / "v0.8.3"
    monkeypatch.setattr(compact.config_mod, "hk_binary", lambda: str(root / "bin" / "herdr-kit"))
    compact.plist_path().parent.mkdir(parents=True)
    compact.plist_path().write_text(compact.render_plist())
    assert compact.service_root() == root
    with pytest.raises(SystemExit):
        compact.install_release("main")


def test_report_counts_per_agent_and_totals(env, capsys):
    env.config()
    now = time.time()
    for at, action, extra in ((now - 3600, "verified", {"ctx_before": 600_000, "ctx_after": 20_000}),
                              (now - 1800, "cleared", {"ctx_before": 400_000, "ctx_after": 50_000}),
                              (now - 900, "deferred", {}),
                              (now - 4000, "prepare", {"ctx_before": 300_000}),
                              (now - 2000, "prepare", {"ctx_before": 500_000}),
                              (now - 1900, "prepare", {"ctx_before": 900_000, "dry_run": True}),
                              (now - 10 * 86400, "verified", {"ctx_before": 900_000, "ctx_after": 1_000})):
        compact.log({"at": iso(at), "session": "s1", "agent": "reviewer", "action": action, **extra})
    compact.log({"at": iso(now - 60), "action": "plugins_reloaded", "session": "s1", "agent": "reviewer"})
    compact.log({"at": iso(now - 60), "action": "watchdog_alarm", "reason": "silent"})
    compact.report(days=7, as_json=True)
    out = json.loads(capsys.readouterr().out)
    assert out["agents"]["s1/reviewer"] == {"compacts": 1, "clears": 1, "prepares": 2, "dry_prepares": 1, "deferred": 1,
                                      "alarms": 0, "resume_failed": 0, "freed": 930_000, "peak": 600_000,
                                      "prepare_median": 400_000, "prepare_max": 500_000}   # dry runs apart
    assert out["total"]["plugins_reloaded"] == 1 and out["total"]["watchdog_alarm"] == 1


def test_report_counts_continuations_and_how_deferred_ones_end(env, capsys):
    """How often a continuation deferred by other prompts is sent versus lapses: after auto-compact Claude Code goes on
    with the task itself, so `continue_deferred` may be common; the first week shows whether it is noise."""
    env.config()
    now = time.time()
    for at, agent, action, extra in ((now - 900, "a", "continue", {}),
                                     (now - 800, "b", "continue_deferred", {"first": "working status"}),
                                     (now - 700, "b", "continue", {}),
                                     (now - 600, "c", "continue_deferred", {"first": "meta text"}),
                                     (now - 500, "c", "continue_skipped", {}),
                                     (now - 400, "d", "continue_skipped", {}),
                                     (now - 300, "e", "continue_failed", {}),
                                     (now - 250, "g", "continue_deferred", {"first": "plain text"}),
                                     (now - 200, "f", "would_continue", {"dry_run": True})):
        compact.log({"at": iso(at), "session": "s1", "agent": agent, "action": action, **extra})
    compact.report(days=7, as_json=True)
    total = json.loads(capsys.readouterr().out)["total"]
    assert total["continuations"] == {"sent": 2, "sent_after_deferral": 1, "deferred": 3, "lapsed": 2,
                                      "lapsed_after_deferral": 1, "failed": 1, "still_deferred": 1}
    compact.report(days=7)
    assert ("continuations: 2 sent (1 after other prompts), 3 deferred (1 still waiting), 2 lapsed (1 after "
            "deferral), 1 failed"
            in capsys.readouterr().out)


@pytest.mark.parametrize("accepts", [False, True])
def test_release_gate_refuses_a_release_that_rejects_the_config(env, monkeypatch, home, accepts):
    target = home / "releases" / "v9.9.9"
    (target / "bin").mkdir(parents=True)
    calls = home / "release-calls"
    launcher = target / "bin" / "herdr-kit"
    launcher.write_text(f"""#!/bin/sh
echo "$*" >> {calls}
if [ "$*" = "compact status" ]; then {'exit 0' if accepts else 'echo "herdr-kit: config error: unknown key(s) x" >&2; exit 1'}; fi
""")
    launcher.chmod(0o755)
    monkeypatch.setattr(compact, "verify_release", lambda tag: (target, "abc123"))
    if accepts:
        compact.install_release("v9.9.9")
        assert calls.read_text().split("\n")[:2] == ["compact status", "compact install"]
        assert env.log()[-1]["action"] == "service_installed"
        assert (target.parent / "current").resolve() == target.resolve()
    else:
        with pytest.raises(SystemExit) as err:
            compact.install_release("v9.9.9")
        assert "does not accept the config" in str(err.value) and "unknown key" in str(err.value)
        assert calls.read_text().split() == ["compact", "status"]          # install never ran


def test_transcript_wins_over_a_stale_record(tmp_path):
    d = tmp_path / "projects" / "-p"
    d.mkdir(parents=True)
    t0 = time.time() - 7200

    def turn(t, n, side=False):
        return {"type": "assistant", "timestamp": iso(t), "isSidechain": side,
                "message": {"usage": {"input_tokens": 10, "cache_read_input_tokens": n, "cache_creation_input_tokens": 0}}}
    lines = [turn(t0, 100_000), turn(t0 + 3600, 500_000), turn(t0 + 3700, 900_000, side=True)]
    (d / "s.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    compact._usage_cache.clear()
    tx = compact.transcript_ctx(tmp_path, "s")
    assert tx[1] == 500_010                                              # main thread only
    rec = {"context_tokens": 100_010, "updated_at": iso(t0)}
    assert compact.current_ctx(rec, {}, tx) == 500_010                   # record two hours behind
    assert compact.current_ctx({**rec, "updated_at": iso(t0 + 3590)}, {}, tx) == 100_010   # within the lag
    verified = {"last": {"action": "verified", "ctx_after": 20_000, "at": t0 + 3650}}
    assert compact.current_ctx(rec, verified, tx) == 20_000              # a later verified compact wins
    with open(d / "s.jsonl", "a") as fh:                                 # a manual /compact after the last turn
        fh.write(json.dumps({"type": "system", "subtype": "compact_boundary", "timestamp": iso(t0 + 3800),
                             "compactMetadata": {"preTokens": 500_010, "postTokens": 30_000}}) + "\n")
    assert compact.transcript_ctx(tmp_path, "s")[1] == 30_000


def test_compact_of_unknown_size_does_not_fall_back_to_the_old_record(tmp_path):
    d = tmp_path / "projects" / "-p"
    d.mkdir(parents=True)
    t0 = time.time() - 7200
    lines = [{"type": "assistant", "timestamp": iso(t0 + 3600),
              "message": {"usage": {"input_tokens": 0, "cache_read_input_tokens": 600_000}}},
             {"type": "system", "subtype": "compact_boundary", "timestamp": iso(t0 + 3700), "compactMetadata": {}}]
    (d / "u.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    compact._usage_cache.clear()
    tx = compact.transcript_ctx(tmp_path, "u")
    assert tx[1] is None
    assert compact.current_ctx({"context_tokens": 600_000, "updated_at": iso(t0)}, {}, tx) is None


def test_record_stale_unverified_when_the_tail_has_only_sidechains(tmp_path):
    d = tmp_path / "projects" / "-p"
    d.mkdir(parents=True)
    t0 = time.time() - 7200
    side = {"type": "assistant", "timestamp": iso(t0 + 3600), "isSidechain": True,
            "message": {"usage": {"input_tokens": 0, "cache_read_input_tokens": 50_000}}}
    (d / "v.jsonl").write_text(json.dumps(side) + "\n")
    compact._usage_cache.clear()
    assert compact.transcript_ctx(tmp_path, "v") is None
    mtime = compact.transcript_mtime(tmp_path, "v")
    rec = {"context_tokens": 300_000, "updated_at": iso(t0)}
    assert compact.ctx_and_source(rec, {}, None, mtime) == (300_000, "record-stale-unverified")
    fresh = {**rec, "updated_at": iso(time.time())}
    assert compact.ctx_and_source(fresh, {}, None, mtime) == (300_000, None)   # record newer than the transcript
    assert compact.ctx_and_source(rec, {}, (t0 + 3600, 1)) == (1, "transcript")

    def verified(at):
        return {"last": {"action": "verified", "ctx_after": 20_000, "at": at}}
    assert compact.ctx_and_source(rec, verified(t0 + 3700), (t0 + 3600, 1)) == (20_000, "verified")
    assert compact.ctx_and_source(rec, verified(t0 + 1800), (t0 + 3600, 1)) == (1, "transcript")
    assert compact.ctx_and_source(rec, verified(t0 + 60), None, mtime) == (20_000, "verified")   # no transcript


# --- size_source = "record_or_transcript": agents without a record -----------------------------------

FALLBACK = {"size_source": "record_or_transcript"}


def test_default_size_source_sizes_agents_without_a_record_from_the_transcript(env):
    cfg = env.config()
    assert cfg.compact["size_source"] == "record_or_transcript"
    env.agent(record=False)
    env.turn(T0 - 60, ctx=350_000, ttl="1h")
    run(cfg, T0)
    row = run(cfg, T0 + 61)[0]
    assert (row["action"], row["ctx"], row["ctx_source"]) == ("prepare", 350_000, "transcript-only")


def test_explicit_record_size_source_keeps_no_record(env):
    cfg = env.config(size_source="record")
    assert cfg.compact["size_source"] == "record"
    env.agent(record=False, ctx=600_000)
    env.turn(T0 - 600, ctx=600_000, ttl="5m")
    run(cfg, T0)
    row = run(cfg, T0 + 61)[0]
    assert (row["action"], row["reason"], row["ctx"]) == ("none", "no record", None)
    assert env.prompts() == [] and env.log() == []


def test_fallback_soft_on_a_warm_transcript_cache_prepares_compacts_and_verifies(env):
    cfg = env.config(**FALLBACK)
    env.agent(record=False)
    env.turn(T0 - 60, ctx=350_000, ttl="1h")                 # cache lives until T0 + 3540
    assert run(cfg, T0)[0]["reason"] == "idle 0 s < 60 s"
    row = run(cfg, T0 + 61)[0]
    assert (row["action"], row["phase"], row["ctx"], row["ctx_source"]) == ("prepare", "soft", 350_000, "transcript-only")
    assert row["reason"] == "soft, cache warm"
    assert env.log()[-1]["ctx_source"] == "transcript-only"
    env.write_default_state(T0 + 70)
    env.ready(T0 + 75, "compact")
    row = run(cfg, T0 + 80)[0]
    assert row["action"] == "compact" and row["reason"] == "READY mode=compact"
    env.boundary(T0 + 100, pre=350_000)
    row = run(cfg, T0 + 120)[0]
    assert (row["ctx"], row["phase"], row["ctx_source"]) == (15_000, "-", "transcript-only")
    assert env.log()[-1]["action"] == "verified"


def test_fallback_five_minute_ttl_goes_cold_and_soft_waits(env):
    cfg = env.config(**FALLBACK)
    env.agent(record=False)
    env.turn(T0 - 600, ctx=350_000, ttl="5m")                # expired at T0 - 300
    run(cfg, T0)
    assert run(cfg, T0 + 61)[0]["reason"] == "soft waits for a warm cache"
    assert env.prompts() == []


def test_fallback_ttl_comes_from_the_last_turn_that_wrote_the_cache(env):
    cfg = env.config(**FALLBACK)
    env.agent(record=False)
    env.turn(T0 - 900, ctx=340_000, ttl="1h")
    env.transcript({"type": "assistant", "timestamp": iso(T0 - 600),     # a read-only turn keeps the 1h TTL
                    "message": {"usage": {"input_tokens": 10, "cache_read_input_tokens": 349_990,
                                          "cache_creation_input_tokens": 0,
                                          "cache_creation": {"ephemeral_1h_input_tokens": 0,
                                                             "ephemeral_5m_input_tokens": 0}}}})
    run(cfg, T0)
    row = run(cfg, T0 + 61)[0]
    assert (row["action"], row["ctx"], row["reason"]) == ("prepare", 350_000, "soft, cache warm")


def test_fallback_hard_on_a_cold_transcript_cache_follows_the_matrix(env):
    cfg = env.config(**FALLBACK)
    env.agent(record=False, ctx=600_000)
    env.turn(T0 - 600, ctx=600_000, ttl="5m")
    run(cfg, T0)
    row = run(cfg, T0 + 61)[0]
    assert row["action"] == "compact" and "cache cold, no prepare turn" in row["reason"]
    assert env.log()[-1]["ctx_source"] == "transcript-only"


def test_fallback_unknown_cache_hard_asks_first_and_soft_waits(env):
    cfg = env.config(prepare_timeout_minutes=15, **FALLBACK)
    env.agent(record=False, ctx=600_000)
    env.turn(T0 - 600, ctx=600_000, ttl=None)                # no cache_creation split: cache state unknown
    run(cfg, T0)
    row = run(cfg, T0 + 61)[0]
    assert (row["action"], row["phase"], row["reason"]) == ("prepare", "hard", "hard, cache unknown")
    assert "READY-FOR-COMPACT id=" in env.prompts()[-1]
    assert run(cfg, T0 + 600)[0]["reason"].startswith("waiting for READY")   # unknown never counts as cold
    row = run(cfg, T0 + 61 + 15 * 60 + 1)[0]
    assert row["action"] == "compact" and "no READY within 15 min" in row["reason"]


def test_fallback_unknown_cache_soft_waits(env):
    cfg = env.config(**FALLBACK)
    env.agent(record=False)
    env.turn(T0 - 60, ctx=350_000, ttl=None)
    run(cfg, T0)
    assert run(cfg, T0 + 61)[0]["reason"] == "soft waits for a warm cache (cache state unknown)"
    assert env.prompts() == []


def test_fallback_hard_while_working_queues_the_request(env):
    cfg = env.config(**FALLBACK)
    env.agent(record=False, status="working", ctx=700_000)
    env.turn(T0 - 600, ctx=700_000, ttl="5m")
    env.transcript({"type": "user", "timestamp": iso(T0 - 5), "message": {"content": "next task"}})
    row = run(cfg, T0)[0]
    assert (row["action"], row["reason"]) == ("prepare", "hard while working (queued)")


def test_fallback_needs_a_size_and_never_overrides_a_record(env, home):
    cfg = env.config(**FALLBACK)
    env.agent(record=False)
    run(cfg, T0)
    assert run(cfg, T0 + 61)[0]["reason"] == "no record; no size in the transcript"
    env.transcript({"type": "system", "subtype": "compact_boundary", "timestamp": iso(T0 + 62),
                    "compactMetadata": {"preTokens": 600_000}})
    assert run(cfg, T0 + 70)[0]["reason"] == "no record; post-compact size unknown"
    (home / "records" / "sid-1.json").write_text("{broken")
    row = run(cfg, T0 + 80)[0]
    assert (row["action"], row["reason"]) == ("none", "unreadable record (JSONDecodeError)")
    env.agent(ctx=900_000, schema=2)
    assert "newer than herdr-kit reads" in run(cfg, T0 + 90)[0]["reason"]
    env.agent(ctx=900_000, ended_at=iso(T0 - 100), updated=T0 - 600)
    assert run(cfg, T0 + 100)[0]["reason"] == "record ended"
    assert env.prompts() == []


def test_size_source_per_rule_and_validation(env, write_config):
    cfg = env.config(size_source="record", extra='[[compact.rule]]\nagents = ["reviewer"]\nsize_source = "record_or_transcript"')
    assert compact.rule_for(cfg.compact, "s1", "reviewer")["size_source"] == "record_or_transcript"
    assert compact.rule_for(cfg.compact, "s1", "other")["size_source"] == "record"
    env.agent(record=False)
    env.turn(T0 - 60, ctx=350_000, ttl="1h")
    run(cfg, T0)
    assert run(cfg, T0 + 61)[0]["action"] == "prepare"
    for bad in ('size_source = "transcript"', '[[compact.rule]]\nsize_source = 1'):
        write_config(f"[compact]\n{bad}\n")
        with pytest.raises(config.ConfigError) as e:
            config.load()
        assert "size_source" in str(e.value) and '"record_or_transcript"' in str(e.value)


def test_once_shows_the_transcript_only_source(env, capsys):
    cfg = env.config(**FALLBACK)
    env.agent(record=False)
    env.turn(T0 - 60, ctx=350_000, ttl="1h")
    compact.once(cfg)
    assert "(ctx_source: transcript-only)" in capsys.readouterr().out


SCENARIOS = [
    ("soft warm", {}, None),
    ("soft cold", {"warm": False}, None),
    ("soft cooling", {"left": 500}, None),
    ("hard warm", {"ctx": 600_000}, None),
    ("hard cold", {"ctx": 600_000, "warm": False}, None),
    ("hard working", {"ctx": 700_000, "status": "working"}, None),
    ("blocked", {"ctx": 900_000, "status": "blocked"}, None),
    ("below soft", {"ctx": 100_000}, None),
    ("stale record, transcript ahead", {"ctx": 100_000, "updated": T0 - 7200}, ("1h", 600_000, T0 - 60)),
    ("record with a transcript", {}, ("5m", 350_000, T0 - 600)),
]


@pytest.mark.parametrize("name,agent,turn", SCENARIOS, ids=[s[0] for s in SCENARIOS])
def test_agents_with_a_record_decide_the_same_whatever_the_size_source(env, name, agent, turn):
    def play(size_source):
        compact._usage_cache.clear()
        for f in ("state.json", "log.ndjson"):
            (compact.root() / f).unlink(missing_ok=True)
        cfg = env.config(size_source=size_source)
        env.agent(**agent)
        out = []
        for at in (T0, T0 + 61, T0 + 200, T0 + 61 + 16 * 60):
            r = run(cfg, at)[0]
            out.append((r["action"], r["reason"], r["phase"], r["ctx"], r.get("ctx_source")))
        return out, [{k: v for k, v in e.items() if k not in ("at", "text")} for e in env.log()]
    if turn:
        env.turn(turn[2], ctx=turn[1], ttl=turn[0])
    a, b = play("record"), play("record_or_transcript")
    assert a == b
    assert all(r[4] != "transcript-only" for r in a[0])


def test_fallback_ttl_does_not_survive_a_compact_boundary(env):
    cfg = env.config(**FALLBACK)
    env.agent(record=False)
    env.turn(T0 - 900, ctx=340_000, ttl="1h")
    env.boundary(T0 - 800, pre=340_000, post=300_000)
    env.transcript({"type": "assistant", "timestamp": iso(T0 - 600),     # no cache_creation split
                    "message": {"usage": {"input_tokens": 10, "cache_read_input_tokens": 349_990,
                                          "cache_creation_input_tokens": 0}}})
    run(cfg, T0)
    row = run(cfg, T0 + 61)[0]
    assert row["reason"] == "soft waits for a warm cache (cache state unknown)" and env.prompts() == []


# --- state files: independent of the session name (0.10.0), the earlier name still read ----------------------


def test_default_state_file_is_named_after_the_agent_only():
    assert compact.DEFAULT_STATE == "~/.local/state/herdr-kit/compact/state/{agent}.md"
    assert compact.LEGACY_STATE == "~/.local/state/herdr-kit/compact/state/{session}-{agent}.md"


def write_state(home, name, at):
    p = home / ".local" / "state" / "herdr-kit" / "compact" / "state" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("state")
    os.utime(p, (at, at))
    return str(p)


def test_state_file_latest_finds_the_earlier_session_named_file(home):
    rule = {"state_file": ""}
    values = {"agent": "reviewer", "session": "s1"}
    new = str(home / ".local" / "state" / "herdr-kit" / "compact" / "state" / "reviewer.md")
    assert compact.state_paths(rule, values) == (new, "")
    old = write_state(home, "s1-reviewer.md", T0)
    assert compact.state_paths(rule, values) == (new, old)                 # only the earlier name exists
    write_state(home, "reviewer.md", T0 + 10)
    assert compact.state_paths(rule, values) == (new, new)                 # the newer of both
    write_state(home, "s1-reviewer.md", T0 + 20)
    assert compact.state_paths(rule, values) == (new, old)


def test_a_rules_own_state_file_ignores_the_earlier_name(home):
    write_state(home, "s1-reviewer.md", T0)
    own = str(home / "mine-*.md")
    rule = {"state_file": own}
    assert compact.state_paths(rule, {"agent": "reviewer", "session": "s1"}) == (own, "")


def test_resume_after_clear_names_the_earlier_state_file(env, home):
    cfg = env.config(resume_template="R {state_file_latest}", prepare_template="P {state_file_latest} {id}")
    old = write_state(home, "s1-reviewer.md", T0 - 100)
    env.agent()
    run(cfg, T0)
    run(cfg, T0 + 61)
    assert env.prompts()[-1].startswith(f"P {old} ")


@pytest.fixture
def release_target(env, monkeypatch, home):
    """A release folder whose launcher accepts the config; verify_release points at it."""
    target = home / "releases" / "v9.9.9"
    (target / "bin").mkdir(parents=True)
    (target / "plugin").mkdir()
    launcher = target / "bin" / "herdr-kit"
    launcher.write_text("#!/bin/sh\nexit 0\n")
    launcher.chmod(0o755)
    monkeypatch.setattr(compact, "verify_release", lambda tag: (target, "abc123"))
    return target


def herdr_plugins(monkeypatch, linked=None, fail=False):
    """Herdr whose plugin list shows herdr-kit linked to `linked` (or absent); returns the recorded plugin calls."""
    from herdr_kit import herdr, setup
    calls = []
    monkeypatch.setattr(herdr, "version", lambda: (0, 9, 3))

    def call(session, *args, check=True, timeout=30):
        calls.append(args)
        if args[:2] == ("plugin", "list"):
            return f"- {setup.PLUGIN_ID} 0.0.0 [local:{linked}]" if linked else ""
        if args[:2] == ("plugin", "link") and fail:
            raise herdr.HerdrError("herdr plugin link failed: no such directory")
        return ""
    monkeypatch.setattr(herdr, "call", call)
    return calls


def test_install_release_links_the_herdr_plugin_from_that_release(release_target, monkeypatch, capsys, env):
    """Herdr's hooks run the code the daemon runs; the previous release's folder is pruned later."""
    calls = herdr_plugins(monkeypatch, linked="/old/releases/v9.9.8/plugin")
    compact.install_release("v9.9.9")
    plugin = str(release_target / "plugin")
    assert ("plugin", "unlink", "herdr-kit") in calls and ("plugin", "link", plugin) in calls
    assert f"Herdr plugin herdr-kit linked to {plugin}" in capsys.readouterr().out
    assert env.log()[-1]["action"] == "service_installed"


def test_install_release_keeps_a_plugin_already_linked_there(release_target, monkeypatch, capsys):
    calls = herdr_plugins(monkeypatch, linked=release_target / "plugin")
    compact.install_release("v9.9.9")
    assert [c for c in calls if c[:2] in (("plugin", "link"), ("plugin", "unlink"))] == []
    assert "Herdr plugin herdr-kit: already linked to" in capsys.readouterr().out


def test_install_release_without_herdr_links_nothing(release_target, monkeypatch, capsys, env):
    from herdr_kit import herdr
    monkeypatch.setattr(herdr, "version", lambda: None)
    calls = []
    monkeypatch.setattr(herdr, "call", lambda *a, **k: calls.append(a))
    compact.install_release("v9.9.9")
    assert calls == [] and "Herdr not found" in capsys.readouterr().out
    assert env.log()[-1]["action"] == "service_installed"


def test_a_plugin_link_failure_is_a_warning_not_a_failed_install(release_target, monkeypatch, capsys, env):
    herdr_plugins(monkeypatch, fail=True)
    compact.install_release("v9.9.9")                   # no SystemExit
    out = capsys.readouterr().out
    assert "warning: Herdr plugin herdr-kit not linked" in out and "no such directory" in out
    assert f"herdr plugin link {release_target / 'plugin'}" in out
    assert env.log()[-1]["action"] == "service_installed"


# --- continue after a verified /compact (owner's decision 2026-10-11) -------------------------------------------

def compacted(env, cfg):
    """A soft prepare, READY mode=compact, /compact and its proof at T0 + 110; the continue is then due."""
    env.agent()
    run(cfg, T0)
    run(cfg, T0 + 61)
    env.write_default_state(T0 + 70)
    env.ready(T0 + 75, "compact")
    assert run(cfg, T0 + 80)[0]["action"] == "compact"
    env.boundary(T0 + 100)
    row = run(cfg, T0 + 110)[0]                     # verified; a short settle before the continue prompt
    assert env.log()[-1]["action"] == "verified"
    assert row["action"] == "none" and "continue" in row["reason"]
    return row


def continues(env):
    return [p for p in env.prompts() if not p.startswith(("/compact", "herdr-kit compact: your context"))]


def test_continue_prompt_once_after_a_verified_compact(env):
    cfg = env.config()
    compacted(env, cfg)
    row = run(cfg, T0 + 120)[0]
    assert row["action"] == "continue"
    [text] = continues(env)
    assert text.startswith("herdr-kit compact:")
    assert env.default_state() in text and "Background tasks" in text
    assert "CronList" in text and "CronCreate" in text and "/compact" in text and "not cleared" in text
    last = env.log()[-1]
    assert (last["action"], last["reason"]) == ("continue", f"after /compact; state {env.default_state()}")
    assert last["text"] == text and last["dry_run"] is False
    for at in (T0 + 130, T0 + 400, T0 + 2000):
        assert run(cfg, at)[0]["action"] != "continue"
    assert len(continues(env)) == 1                 # never twice for one compact


def user(env, at, content, **extra):
    env.transcript({"type": "user", "timestamp": iso(at), "message": {"role": "user", "content": content}, **extra})


DEFERRED = "Since the /compact other prompts have been handled already."


def test_continue_deferred_by_someone_elses_prompt_goes_when_idle_again(env):
    """A short prompt after the proving compact_boundary ends inside CONTINUE_GRACE, so the status shows nothing.
    The continuation is not dropped (an agent without its own tick would stall) but goes once the agent is idle
    again, asking to check the state file against the work done since (reviewer, 2026-10-12 02:45)."""
    cfg = env.config()
    compacted(env, cfg)
    user(env, T0 + 112, "zrób jeszcze przegląd PR #4")
    row = run(cfg, T0 + 120)[0]
    assert row["action"] != "continue" and continues(env) == []
    last = env.log()[-1]
    assert (last["action"], last["first"]) == ("continue_deferred", "plain text")
    assert "przegląd" not in json.dumps(last)                          # the kind only, never the words
    assert run(cfg, T0 + 122)[0]["action"] != "continue"                # settles first
    assert run(cfg, T0 + 126)[0]["action"] == "continue"
    [text] = continues(env)
    assert text.startswith(DEFERRED) and env.default_state() in text
    assert actions(env).count("continue_deferred") == 1


def test_continue_ignores_the_compacts_own_entries(env):
    """/compact writes a summary, the command and its output as user entries; they are not someone's prompt."""
    cfg = env.config()
    compacted(env, cfg)
    user(env, T0 + 101, "This session is being continued from a previous conversation…", isCompactSummary=True)
    user(env, T0 + 101, "<command-name>/compact</command-name>\n<command-message>compact</command-message>")
    user(env, T0 + 101, "<local-command-stdout>Compacted</local-command-stdout>")
    user(env, T0 + 101, [{"type": "text", "text": "<local-command-caveat>Caveat</local-command-caveat>"}], isMeta=True)
    user(env, T0 + 102, [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}])
    user(env, T0 + 102, [{"type": "text", "text": "Base directory for this skill: /p/skills/x\n# X"}], isMeta=True)
    assert run(cfg, T0 + 120)[0]["action"] == "continue"


@pytest.mark.parametrize("text, first", [
    ("Rollout ring 2b: check the soak", "meta text"),
    ("Another Claude session sent a message:\n<cross-session-message from=\"x\">hi</cross-session-message>",
     "meta <cross-session-message>")])
def test_continue_deferred_by_a_cron_prompt_or_a_message(env, text, first):
    """Claude Code writes cron prompts and other sessions' messages as meta entries; they are new work all the same."""
    cfg = env.config()
    compacted(env, cfg)
    user(env, T0 + 112, text, isMeta=True)
    run(cfg, T0 + 120)
    assert continues(env) == [] and env.log()[-1]["first"] == first
    run(cfg, T0 + 130)
    assert continues(env)[0].startswith(DEFERRED)


def test_continue_ignores_a_prompt_before_the_boundary(env):
    cfg = env.config()
    env.agent()
    run(cfg, T0)
    run(cfg, T0 + 61)
    env.write_default_state(T0 + 70)
    env.ready(T0 + 75, "compact")
    assert run(cfg, T0 + 80)[0]["action"] == "compact"
    user(env, T0 + 90, "a prompt the compact turn already covered")
    env.boundary(T0 + 100)
    run(cfg, T0 + 110)
    assert run(cfg, T0 + 120)[0]["action"] == "continue"


def test_continue_waits_while_the_agent_works(env):
    cfg = env.config()
    compacted(env, cfg)
    env.agent(status="working")
    row = run(cfg, T0 + 120)[0]
    assert row["action"] == "none" and row["reason"] == "continue after /compact: waiting for idle"
    assert continues(env) == []
    env.agent()
    run(cfg, T0 + 200)                              # idle seen now: settles first
    assert continues(env) == []
    assert run(cfg, T0 + 206)[0]["action"] == "continue"
    assert len(continues(env)) == 1


def test_continue_lapses_when_the_agent_never_idles_in_time(env):
    """Blocked (a permission prompt) is not work: the continuation is not deferred and lapses after verify_minutes."""
    cfg = env.config(verify_minutes=10)
    compacted(env, cfg)
    env.agent(status="blocked")
    run(cfg, T0 + 120)
    run(cfg, T0 + 110 + 601)
    assert env.log()[-1]["action"] == "continue_skipped"
    env.agent()
    run(cfg, T0 + 800)
    run(cfg, T0 + 900)
    assert continues(env) == []


def test_deferred_continue_waits_past_verify_minutes_and_lapses_after_a_day(env):
    cfg = env.config(verify_minutes=10)
    compacted(env, cfg)
    env.agent(status="working")
    run(cfg, T0 + 110 + compact.CONTINUE_GRACE + 5)
    assert env.log()[-1]["first"] == "working status"
    run(cfg, T0 + 3600)                                                  # long work: still deferred, not dropped
    assert "continue_skipped" not in actions(env)
    run(cfg, T0 + 110 + compact.CONTINUE_GRACE + 5 + compact.CONTINUE_DEFERRED_MAX + 1)
    assert env.log()[-1]["action"] == "continue_skipped" and "after other prompts" in env.log()[-1]["reason"]


def test_continue_not_sent_while_halted(env):
    cfg = env.config()
    compacted(env, cfg)
    os.makedirs(os.path.dirname(cfg.compact["halt_file"]), exist_ok=True)
    open(cfg.compact["halt_file"], "w").close()
    assert run(cfg, T0 + 120)[0]["reason"] == "halted (continue prompt not sent)"
    assert continues(env) == []
    os.remove(cfg.compact["halt_file"])
    assert run(cfg, T0 + 130)[0]["action"] == "continue"


def test_continue_in_dry_run_is_logged_once_and_kept(env):
    cfg = env.config()
    compacted(env, cfg)
    dry = env.config(dry_run=True)                  # as `hk compact once --dry-run` does
    assert run(dry, T0 + 120)[0]["action"] == "would_continue"
    assert run(dry, T0 + 130)[0]["action"] == "would_continue"
    assert continues(env) == []
    assert actions(env).count("would_continue") == 1
    assert env.log()[-1]["dry_run"] is True
    assert run(cfg, T0 + 140)[0]["action"] == "continue"   # the live daemon still sends it


def test_continue_template_override_per_rule_wins(env):
    cfg = env.config(extra='[[compact.rule]]\nagents = ["reviewer"]\ncontinue_template = "GO ON {state_file_latest}"')
    compacted(env, cfg)
    run(cfg, T0 + 120)
    assert continues(env) == [f"GO ON {env.default_state()}"]


@pytest.mark.parametrize("extra, keys", [("", {"continue_after_compact": False}),
                                         ('[[compact.rule]]\nagents = ["rev*"]\ncontinue_after_compact = false', {})])
def test_continue_switched_off(env, extra, keys):
    cfg = env.config(extra=extra, **keys)
    env.agent()
    run(cfg, T0)
    run(cfg, T0 + 61)
    env.write_default_state(T0 + 70)
    env.ready(T0 + 75, "compact")
    run(cfg, T0 + 80)
    env.boundary(T0 + 100)
    run(cfg, T0 + 110)
    assert [run(cfg, at)[0]["action"] for at in (T0 + 120, T0 + 200)] == ["none", "none"]
    assert continues(env) == []
    assert "continue" not in actions(env)


def test_continue_runs_the_start_prompt_first(env):
    cfg = env.config(project_extra='start_prompts = { reviewer = "/team-start" }')
    compacted(env, cfg)
    run(cfg, T0 + 120)
    [text] = continues(env)
    assert not text.startswith("/")                 # a leading /command would take the rest as its arguments
    assert text.index("/team-start") < text.index("herdr-kit compact:")
    assert env.default_state() in text


def test_continue_after_a_compact_without_ready_names_the_latest_state_file(env):
    cfg = env.config()
    env.write_default_state(T0 - 100)
    env.agent(ctx=600_000, warm=False)
    run(cfg, T0)
    assert run(cfg, T0 + 61)[0]["action"] == "compact"          # hard on a cold cache, no prepare turn
    env.boundary(T0 + 70, pre=600_000)
    run(cfg, T0 + 80)
    assert run(cfg, T0 + 90)[0]["action"] == "continue"
    assert env.default_state() in continues(env)[0]


def test_no_continue_after_clear(env):
    cfg = env.config()
    env.agent()
    run(cfg, T0)
    run(cfg, T0 + 61)
    env.write_default_state(T0 + 70)
    ident = env.ready(T0 + 75, "clear")
    run(cfg, T0 + 80)
    env.agent(sid="sid-2", ctx=40_000, updated=T0 + 85)
    assert run(cfg, T0 + 90)[0]["action"] == "resume"
    env.say(T0 + 95, f"RESUMED id={ident} state={env.default_state()}", sid="sid-2")
    run(cfg, T0 + 100)
    run(cfg, T0 + 200)
    assert "continue" not in actions(env) and env.prompts()[-1].endswith(f"state={env.default_state()}")


def test_continue_keys_validation(write_config, home):
    write_config('[compact]\ncontinue_after_compact = "yes"\ncontinue_template = ""\n'
                 '[[compact.rule]]\ncontinue_template = "{nope}"\n')
    with pytest.raises(config.ConfigError) as e:
        config.load()
    text = str(e.value)
    assert "compact.continue_after_compact = 'yes': use true or false" in text
    assert "compact.continue_template: empty" in text and "continue_after_compact = false" in text
    assert "compact.rule[0].continue_template: bad placeholder" in text
    write_config('[compact]\n[[compact.rule]]\nagents = ["a"]\ncontinue_after_compact = false\n'
                 'continue_template = "C {state_file_latest} {now:%H:%M}"\n')
    st = config.load().compact
    assert st["continue_after_compact"] is True
    r = compact.rule_for(st, "s", "a")
    assert (r["continue_after_compact"], r["continue_template"]) == (False, "C {state_file_latest} {now:%H:%M}")


def test_failed_continue_is_logged_not_retried_and_counted_as_lost(env, monkeypatch, capsys):
    cfg = env.config()
    compacted(env, cfg)
    real = compact.herdr.call

    def call(session, *args, **kw):
        if args[:2] == ("agent", "prompt") and "not cleared" in args[3]:
            raise compact.herdr.HerdrError("pane gone")
        return real(session, *args, **kw)
    monkeypatch.setattr(compact.herdr, "call", call)
    row = run(cfg, T0 + 120)[0]
    assert row["reason"] == "continue prompt failed: pane gone"
    assert env.log()[-1]["action"] == "continue_failed"
    assert any("continue prompt" in a and "reviewer" in a for a in env.alarms_sent)    # the agent is left idle
    run(cfg, T0 + 140)
    assert actions(env).count("continue_failed") == 1
    compact.report(days=7, now=T0 + 200, as_json=True)
    per = json.loads(capsys.readouterr().out)["agents"]["s1/reviewer"]
    assert per["resume_failed"] == 1


def test_compact_in_flight_from_an_earlier_release_gets_no_continue(env):
    cfg = env.config()
    env.agent(ctx=600_000, warm=False)
    run(cfg, T0)
    assert run(cfg, T0 + 61)[0]["action"] == "compact"
    with compact.state() as data:                   # written by a release without this step: no values
        data["s1/w1:p1"]["inflight"].pop("values")
    env.boundary(T0 + 70, pre=600_000)
    run(cfg, T0 + 80)
    run(cfg, T0 + 90)
    assert actions(env) == ["compact", "verified"] and env.prompts() == ["/compact"]


def test_continue_after_the_agent_worked_on_something_else_asks_to_check_the_state(env):
    """A prompt from someone else after the proof (the agent works past the settle grace, then idles): the state
    file written before /compact may be stale by then, so the continuation asks to compare it with the work done."""
    cfg = env.config()
    compacted(env, cfg)
    env.agent(status="working")
    run(cfg, T0 + 110 + compact.CONTINUE_GRACE + 5)
    assert env.log()[-1]["action"] == "continue_deferred"
    env.agent()
    run(cfg, T0 + 300)
    run(cfg, T0 + 310)
    [text] = continues(env)
    assert text.startswith(DEFERRED)


def test_busy_right_after_the_proof_is_the_compact_settling(env):
    """Within the grace after the proof a working status is the compact turn finishing, not new work."""
    cfg = env.config()
    compacted(env, cfg)
    env.agent(status="working")
    run(cfg, T0 + 110 + compact.CONTINUE_GRACE - 5)
    env.agent()
    run(cfg, T0 + 200)
    assert run(cfg, T0 + 206)[0]["action"] == "continue"


def test_plain_install_links_the_plugin_of_the_code_it_installs(env, monkeypatch, capsys):
    """`hk compact install` from a checkout moves the daemon back there; the plugin follows, or Herdr's hooks would
    keep running the release the daemon left."""
    from herdr_kit import cli, setup
    calls = herdr_plugins(monkeypatch, linked="/x/releases/v9.9.9/plugin")
    monkeypatch.setattr(compact, "install", lambda: print("installed"))
    cli.main(["compact", "install"])
    plugin = str((setup.ROOT / "plugin").resolve())
    assert ("plugin", "link", plugin) in calls
    assert f"Herdr plugin herdr-kit linked to {plugin}" in capsys.readouterr().out


def test_soft_never_acts_without_ready_on_a_short_idle(env):
    """A short idle counts only for an answer: an asked agent without READY gets no /compact or /clear at soft."""
    cfg = env.config(min_idle_seconds=3000)
    env.agent(left=500)
    assert run(cfg, T0)[0]["action"] == "prepare"
    env.agent(updated=T0 + 20, left=3600)                # a turn without READY (the agent works on its step)
    run(cfg, T0 + 25)
    for t in (40, 600, 3000, 7200):
        row = run(cfg, T0 + t)[0]
        assert row["action"] not in ("compact", "clear"), (t, row)      # a new prepare later is fine
    assert not [x for x in env.prompts() if x.startswith(("/compact", "/clear"))]


def test_an_expired_request_does_not_shorten_min_idle(env):
    """Only a live request counts: after it expired, soft waits min_idle again (2026-10-15: pulse was asked anew on a
    warm cache two minutes after a turn, because its old request still shortened the idle)."""
    cfg = env.config(min_idle_seconds=3000)
    env.agent(left=500)
    assert run(cfg, T0)[0]["action"] == "prepare"
    late = T0 + 4 * 3600                                 # long past cooldown + timeout, no READY ever came
    env.agent(updated=late - 120, left=3600)             # a recent turn, warm cache
    row = run(cfg, late)[0]
    assert row["action"] == "none" and "< 3000 s" in row["reason"]


WATCH_CFG = '''
[[watch]]
name = "ci"
agent = "s1/reviewer"
command = ["x.sh"]
every = "5m"
'''


def test_compact_tick_survives_a_watch_error(env, monkeypatch):
    from herdr_kit import watch

    def boom(cfg, now, failed=None):
        raise RuntimeError("watch broke")
    monkeypatch.setattr(watch, "tick", boom)
    env.agent()
    rows = run(env.config(), T0)
    assert rows and "watch_error" in actions(env)


def test_a_halted_tick_still_runs_the_watches(env, monkeypatch):
    from herdr_kit import watch
    seen = []
    monkeypatch.setattr(watch, "tick", lambda cfg, now, failed=None: seen.append(now) or [])
    env.agent()
    run(env.config(enabled=False), T0)
    assert seen == [T0]


def test_a_dry_run_does_not_start_watches(env, monkeypatch, capsys):
    from herdr_kit import watch
    seen = []
    monkeypatch.setattr(watch, "tick", lambda cfg, now, failed=None: seen.append(now) or [])
    env.agent()
    compact.once(env.config(), dry_run=True)
    assert seen == []


def test_a_failed_watch_start_is_logged(env, monkeypatch):
    from herdr_kit import watch

    def tick(cfg, now, failed=None):
        failed.append(("ci", "no such file"))
        return []
    monkeypatch.setattr(watch, "tick", tick)
    env.agent()
    run(env.config(), T0)
    row, = [e for e in env.log() if e["action"] == "watch_error"]
    assert row["watch"] == "ci" and row["error"] == "no such file"


def test_watches_start_under_the_default_dry_run(env, home, monkeypatch, write_config):
    from herdr_kit import watch
    seen = []
    monkeypatch.setattr(watch, "tick", lambda cfg, now, failed=None: seen.append(now) or [])
    env.agent()
    write_config(f'''
[context]
state_dir = "{home / "records"}"
[[session]]
name = "s1"
[[project]]
name = "rk"
path = "~/rk"
agents = ["reviewer"]
''')
    cfg = config.load()
    assert cfg.compact["dry_run"] is True       # the shipped default
    run(cfg, T0)
    assert seen == [T0]


def test_a_dry_run_once_passes_no_watches_flag(env, monkeypatch):
    from herdr_kit import watch
    seen = []
    monkeypatch.setattr(watch, "tick", lambda cfg, now, failed=None: seen.append(now) or [])
    env.agent()
    compact.once(env.config(dry_run=True), dry_run=True)
    assert seen == []
    compact.once(env.config(), dry_run=False)
    assert len(seen) == 1


def test_the_tick_runs_the_lane_governor_even_halted_and_survives_it(env, monkeypatch):
    from herdr_kit import lanes
    seen = []
    monkeypatch.setattr(lanes, "tick", lambda cfg, log=None, now=None: seen.append(now) or [])
    env.agent()
    run(env.config(enabled=False), T0)
    assert seen == [T0]

    def boom(cfg, log=None, now=None):
        raise RuntimeError("lanes broke")
    monkeypatch.setattr(lanes, "tick", boom)
    assert run(env.config(), T0) and "lane_error" in actions(env)


def test_a_dry_run_does_not_run_the_lane_governor(env, monkeypatch):
    from herdr_kit import lanes
    seen = []
    monkeypatch.setattr(lanes, "tick", lambda cfg, log=None, now=None: seen.append(now) or [])
    env.agent()
    compact.once(env.config(), dry_run=True)
    assert seen == []


def test_daemon_plist_runs_interactive():
    # Background puts every Herdr server the daemon starts (hk handoff) at PRI 4, and every pane with it
    plist = compact.render_plist()
    assert "<key>ProcessType</key><string>Interactive</string>" in plist
    assert "Background" not in plist


def test_watchdog_alarms_once_for_a_project_folder_that_is_gone(env, capsys):
    """The daemon loads the config without checking paths, so a folder removed under a live agent stayed silent until
    someone ran `hk doctor` (api-autoscale, 2026-11-02 11:40-11:46)."""
    cfg = env.config(interval=15)
    compact.heartbeat(True)
    folder = Path(cfg.projects[0].path)
    folder.mkdir(parents=True, exist_ok=True)
    assert compact.watchdog_check(cfg) == ("", "")
    folder.rmdir()
    kind, text = compact.watchdog_check(cfg)
    assert kind == f"project_gone:{cfg.projects[0].name}" and str(folder) in text and "hk doctor" in text
    assert compact.watchdog(cfg) == 1 and compact.watchdog(cfg) == 1
    assert len(env.alarms_sent) == 1 and str(folder) in env.alarms_sent[0]
    folder.mkdir()
    assert compact.watchdog(cfg) == 0
    assert [e["action"] for e in env.log()] == ["watchdog_alarm", "watchdog_ok"]


def test_watchdog_plist_stays_background():
    assert "<key>ProcessType</key><string>Background</string>" in compact.render_watchdog_plist()


def low_server_log():
    return [e for e in (json.loads(x) for x in compact.log_path().read_text().splitlines())
            if e.get("action") == "server_low_priority"] if compact.log_path().exists() else []


def test_low_server_alarms_once_per_pid(home, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    alarms = []
    monkeypatch.setattr(compact, "alarm", lambda s, text: alarms.append((s, text)))
    first = compact.note_low_server("sess-a", probe=lambda s: (10, 4))
    second = compact.note_low_server("sess-a", probe=lambda s: (10, 4))
    assert first == second == compact.LOW_SERVER_TEXT.format(s="sess-a", n=4)
    assert "PRI 4" in first and "herdr-kit down sess-a" in first
    assert alarms == [("sess-a", first)]
    assert [(e["session"], e["pid"], e["pri"]) for e in low_server_log()] == [("sess-a", 10, 4)] * 2


def test_new_pid_alarms_again(home, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    alarms = []
    monkeypatch.setattr(compact, "alarm", lambda s, text: alarms.append(s))
    compact.note_low_server("sess-a", probe=lambda s: (10, 4))
    compact.note_low_server("sess-a", probe=lambda s: (11, 4))
    assert alarms == ["sess-a", "sess-a"]


@pytest.mark.parametrize("reading", [(10, 31), (10, 21), None])
def test_healthy_or_unknown_silent(home, monkeypatch, reading):
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    alarms = []
    monkeypatch.setattr(compact, "alarm", lambda s, text: alarms.append(s))
    assert compact.note_low_server("sess-a", probe=lambda s: reading) == ""
    assert alarms == [] and low_server_log() == []


def test_corrupt_state_still_alarms(home, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    alarms = []
    monkeypatch.setattr(compact, "alarm", lambda s, text: alarms.append(s))
    (compact.root() / "server-priority.json").write_text("{")
    assert compact.note_low_server("sess-a", probe=lambda s: (10, 20))
    assert alarms == ["sess-a"]


def test_failing_alarm_still_records_and_returns(home, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    calls = []

    def broken(s, text):
        calls.append(s)
        raise TimeoutError("osascript")
    monkeypatch.setattr(compact, "alarm", broken)
    text = compact.note_low_server("sess-a", probe=lambda s: (10, 4))
    assert text == compact.LOW_SERVER_TEXT.format(s="sess-a", n=4)
    compact.note_low_server("sess-a", probe=lambda s: (10, 4))
    assert calls == ["sess-a"]


def test_pri_20_is_low_21_is_not(home, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    monkeypatch.setattr(compact, "alarm", lambda s, text: None)
    assert compact.note_low_server("s", probe=lambda s: (10, 20))
    assert compact.note_low_server("s", probe=lambda s: (10, 21)) == ""


def test_install_rewrites_a_background_plist_as_interactive(env, monkeypatch):
    monkeypatch.setattr(compact.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(compact, "migrate_labels", lambda: [])
    ran = []
    monkeypatch.setattr(compact.subprocess, "run", lambda cmd, **kw: ran.append(cmd) or
                        compact.subprocess.CompletedProcess(cmd, 0, "", ""))
    p = compact.plist_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(compact.render_plist().replace("Interactive", "Background"))
    compact.install()
    assert "<string>Interactive</string>" in p.read_text()
    assert ["launchctl", "bootstrap", f"gui/{os.getuid()}", str(p)] in ran


def test_low_server_reads_the_server_by_its_socket(home, monkeypatch):
    """The daemon reads a bare `herdr server` (started by its client) the same way doctor does."""
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    asked = []
    monkeypatch.setattr(compact.herdr, "session_socket", lambda s: f"/h/{s}/herdr.sock")
    monkeypatch.setattr(compact.herdr, "server_priority", lambda s, **kw: asked.append((s, kw)) or (10, 31))
    assert compact.note_low_server("sess-d") == ""
    assert asked == [("sess-d", {"socket": "/h/sess-d/herdr.sock"})]



def inbox_message(body, at, name="1-aa", sender="lead-desk"):
    from herdr_kit import inbox
    d = inbox.box("s1", "reviewer")
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}.json").write_text(json.dumps({"id": name, "at": iso(at), "from": sender, "pane": False,
                                                "to": "s1/reviewer", "wake": False, "body": body}))


NUDGE = '[inbox]\nidle_nudge_minutes = 15\n[msg_policy]\nunlimited = ["lead-desk"]\n'


def test_a_wake_sent_during_our_clear_is_typed_once_after_the_resume(env, monkeypatch):
    from herdr_kit import herdr, inbox

    def not_found(*args, **kw):
        raise herdr.HerdrError("herdr agent prompt failed: agent_not_found")
    cfg = env.config(extra="[inbox]\nidle_nudge_minutes = 0\n")
    env.agent()
    run(cfg, T0)
    run(cfg, T0 + 61)
    env.write_default_state(T0 + 70)
    ident = env.ready(T0 + 75, "clear")
    assert run(cfg, T0 + 80)[0]["action"] == "clear"
    env.agent(sid="sid-2", ctx=40_000, updated=T0 + 85, name=None)
    with monkeypatch.context() as m:
        m.setattr(herdr, "prompt", not_found)
        msg, err = inbox.send("s1/reviewer", "OPEN-045?", sender="operator", wake=True)
    assert err is None and msg["clearing"] is True
    assert run(cfg, T0 + 90)[0]["action"] == "resume"
    env.agent(sid="sid-2", ctx=42_000, updated=T0 + 92)
    assert nudges(env) == []                                   # not into a pane whose resume is in flight
    env.say(T0 + 95, f"RESUMED id={ident} state={env.default_state()}", sid="sid-2")
    for at in (100, 130, 160):
        run(cfg, T0 + at)
    assert len(nudges(env)) == 1 and inbox.pending("s1", "reviewer") == []


def nudges(env):
    return [p for p in env.prompts() if "OPEN-045" in p]


def test_tick_prompts_an_idle_agent_whose_inbox_message_waited_past_the_nudge_time(env):
    cfg = env.config(extra=NUDGE)
    env.agent("idle", ctx=1000)
    inbox_message("OPEN-045?", T0 - 20 * 60)
    run(cfg, T0)
    assert len(nudges(env)) == 1 and "inbox_nudge" in actions(env)


def test_a_done_agent_is_nudged_too(env):
    cfg = env.config(extra=NUDGE)
    env.agent("done", ctx=1000)
    inbox_message("OPEN-045?", T0 - 20 * 60)
    run(cfg, T0)
    assert len(nudges(env)) == 1


def test_the_next_tick_does_not_prompt_again(env):
    cfg = env.config(extra=NUDGE)
    env.agent("idle", ctx=1000)
    inbox_message("OPEN-045?", T0 - 20 * 60)
    run(cfg, T0)
    run(cfg, T0 + 30)
    run(cfg, T0 + 600)
    assert len(nudges(env)) == 1


def test_a_fresh_message_waits_and_zero_minutes_is_off_at_the_tick(env):
    cfg = env.config(extra=NUDGE)
    env.agent("idle", ctx=1000)
    inbox_message("OPEN-045?", T0 - 60)
    run(cfg, T0)
    assert nudges(env) == []
    off = env.config(extra=NUDGE.replace("= 15", "= 0"))
    inbox_message("OPEN-045?", T0 - 3 * 3600, name="0-old")
    run(off, T0)
    assert nudges(env) == []


def test_a_status_from_an_agent_is_not_nudged(env):
    cfg = env.config(extra=NUDGE)
    env.agent("idle", ctx=1000)
    inbox_message("OPEN-045 merged at 12:00", T0 - 3 * 3600, sender="s1/bob")
    run(cfg, T0)
    assert nudges(env) == []


def test_a_working_agent_halted_compact_and_dry_run_are_left_alone(env):
    inbox_message("OPEN-045?", T0 - 20 * 60)
    env.agent("working", ctx=1000)
    run(env.config(extra=NUDGE), T0)
    env.agent("idle", ctx=1000)
    run(env.config(extra=NUDGE, enabled=False), T0)
    run(env.config(extra=NUDGE, dry_run=True), T0)
    compact.tick(env.config(extra=NUDGE), now=T0, attached=lambda s: False, send=False)
    assert nudges(env) == []


def test_a_focused_pane_of_an_attached_session_is_not_typed_into(env):
    cfg = env.config(extra=NUDGE)
    env.agent("idle", ctx=1000, focused=True)
    inbox_message("OPEN-045?", T0 - 20 * 60)
    run(cfg, T0, attached=True)
    assert nudges(env) == []
    run(cfg, T0 + 60, attached=False)
    assert len(nudges(env)) == 1


def test_an_excluded_agent_is_not_nudged(env):
    cfg = env.config(extra=NUDGE + '[[compact.rule]]\nagents = ["reviewer"]\nexclude = true\n')
    env.agent("idle", ctx=1000)
    inbox_message("OPEN-045?", T0 - 20 * 60)
    run(cfg, T0)
    assert nudges(env) == []


def test_an_agent_that_changed_state_since_the_listing_is_not_typed_into(env, monkeypatch):
    from herdr_kit import herdr
    cfg = env.config(extra=NUDGE)
    env.agent("idle", ctx=1000, seq=1)
    inbox_message("OPEN-045?", T0 - 20 * 60)
    real = herdr.result

    def moved(session, *args, **kw):
        out = real(session, *args, **kw)
        if args[:2] == ("agent", "get") and out.get("agent"):
            out["agent"] = {**out["agent"], "state_change_seq": 2}
        return out
    monkeypatch.setattr(herdr, "result", moved)
    run(cfg, T0)
    assert nudges(env) == []


def test_a_failing_prompt_is_logged_retried_a_few_times_and_then_left(env, monkeypatch):
    from herdr_kit import herdr, inbox
    cfg = env.config(extra=NUDGE)
    env.agent("idle", ctx=1000)
    inbox_message("OPEN-045?", T0 - 20 * 60)
    tries = []

    def boom(session, *args, **kw):
        if args[:2] == ("agent", "prompt"):
            tries.append(args)
            raise herdr.HerdrError("no pane")
        return herdr.run(session, *args, **kw) if hasattr(herdr, "run") else None
    real = herdr.call
    monkeypatch.setattr(herdr, "call", lambda s, *a, **k: boom(s, *a, **k) if a[:2] == ("agent", "prompt") else real(s, *a, **k))
    seen = []
    for at in (0, 1, 119, 130, 140, 249, 400, 410, 5000, 90000):
        run(cfg, T0 + at)
        seen.append(len(tries))
    assert seen == [1, 1, 1, 2, 2, 2, 3, 3, 3, 3]          # pauses of 120 s and 240 s, then no more
    assert len(tries) == compact.INBOX_NUDGE_TRIES
    failed = [e for e in env.log() if e["action"] == "inbox_nudge_failed"]
    assert [e["tries"] for e in failed] == [1, 2, 3] and failed[-1]["final"] is True
    assert len(inbox.pending("s1", "reviewer")) == 1


def direct(env, row=None, e=None, ag=None, now=T0):
    """inbox_nudge called by hand for an idle agent with an old message from a person."""
    cfg = env.config(extra=NUDGE)
    env.agent("idle", ctx=1000)
    inbox_message("OPEN-045?", T0 - 20 * 60)
    agent = ag or {"name": "reviewer", "pane_id": "w1:p1", "agent_status": "idle", "state_change_seq": 1, "focused": False}
    compact.inbox_nudge(cfg, cfg.sessions[0], agent, row or {"action": "none", "reason": ""},
                        {} if e is None else e, lambda: False, lambda: None, now)


def test_a_decision_in_this_tick_inflight_work_and_excluded_conversations_hold_the_nudge_back(env):
    direct(env, row={"action": "prepare", "reason": ""})
    direct(env, e={"inflight": {"kind": "clear"}})
    direct(env, row={"action": "none", "reason": "excluded"})
    direct(env, row={"action": "none", "reason": compact.NESTED_UNKNOWN})
    direct(env, ag={"name": "reviewer", "pane_id": "w1:p1", "agent_status": "working", "state_change_seq": 1})
    assert nudges(env) == []
    direct(env)          # positive control: the same call without any of them prompts
    assert len(nudges(env)) == 1


def test_an_agent_that_is_no_longer_idle_in_a_fresh_read_is_not_typed_into(env, monkeypatch):
    from herdr_kit import herdr
    real = herdr.result

    def busy(session, *args, **kw):
        out = real(session, *args, **kw)
        if args[:2] == ("agent", "get") and out.get("agent"):
            out["agent"] = {**out["agent"], "agent_status": "working"}
        return out
    monkeypatch.setattr(herdr, "result", busy)
    direct(env)
    assert nudges(env) == []


def test_an_agent_name_that_is_not_a_herdr_name_is_skipped(env):
    from herdr_kit import inbox
    cfg = env.config(extra=NUDGE)
    env.agent("idle", ctx=1000)
    d = inbox.box("s1", "Bad Name")
    d.mkdir(parents=True)
    (d / "1-aa.json").write_text(json.dumps({"id": "1-aa", "at": iso(T0 - 1200), "from": "lead-desk", "pane": False,
                                             "to": "s1/Bad Name", "wake": False, "body": "OPEN-045?"}))
    ag = {"name": "Bad Name", "pane_id": "w1:p1", "agent_status": "idle", "state_change_seq": 1, "focused": False}
    compact.inbox_nudge(cfg, cfg.sessions[0], ag, {"action": "none", "reason": ""}, {}, lambda: False, lambda: None, T0)
    assert nudges(env) == [] and len(list(d.glob("*.json"))) == 1


def test_a_background_task_started_further_back_than_the_tail_window_counts(env, monkeypatch):
    monkeypatch.setattr(compact, "TAIL_BYTES", 512)
    cfg = env.config()
    env.agent()
    use_result(env, T0 - 30, "Command running in background with ID: bki52gsof. Output is being written to: /tmp/x")
    for _ in range(40):
        env.say(T0 - 20, "x" * 100)
    run(cfg, T0)
    assert run(cfg, T0 + 61)[0]["reason"] == "background: shell bki52gsof"


def background_line(task, use="toolu_1"):
    return json.dumps({"type": "user", "timestamp": iso(T0), "message": {"content": [
        {"type": "tool_result", "tool_use_id": use,
         "content": f"Command running in background with ID: {task}. Output is being written to: /tmp/x"}]}}) + "\n"


def test_background_tasks_read_a_line_written_in_two_parts(home, monkeypatch):
    monkeypatch.setattr(compact, "_tasks_cache", {})
    d = home / ".claude_x" / "projects" / "-rk"
    d.mkdir(parents=True)
    line = background_line("bhalf0001")
    (d / "sid-1.jsonl").write_text(line[:40])                       # the writer has not finished the line
    assert compact.background_tasks(home / ".claude_x", "sid-1", T0, 180) == ([], [])
    with open(d / "sid-1.jsonl", "a") as fh:
        fh.write(line[40:])
    assert [t["id"] for t in compact.background_tasks(home / ".claude_x", "sid-1", T0, 180)[0]] == ["bhalf0001"]


def test_background_tasks_rescan_a_transcript_replaced_by_a_shorter_one(home, monkeypatch):
    monkeypatch.setattr(compact, "_tasks_cache", {})
    d = home / ".claude_x" / "projects" / "-rk"
    d.mkdir(parents=True)
    (d / "sid-1.jsonl").write_text(background_line("bfirst001") + background_line("bfirst002", "toolu_2"))
    assert len(compact.background_tasks(home / ".claude_x", "sid-1", T0, 180)[0]) == 2
    (d / "sid-1.jsonl").write_text(background_line("bother001"))
    assert [t["id"] for t in compact.background_tasks(home / ".claude_x", "sid-1", T0, 180)[0]] == ["bother001"]


@pytest.mark.parametrize("chunk", [1, 3, 7, 64, 1 << 20])
def test_lines_from_end_gives_every_line_last_first_whatever_the_piece_size(tmp_path, chunk):
    lines = [b"a", b"x" * 50, b"bc", b"", b"d" * 9, b"last-without-newline"]
    f = tmp_path / "t.jsonl"
    f.write_bytes(b"\n".join(lines))
    assert list(compact.lines_from_end(f, chunk)) == [x for x in reversed(lines) if x]


def test_a_task_scan_forgets_each_call_once_its_result_is_read(tmp_path):
    # the daemon keeps one scan per transcript for its whole life: it must not hold every call of an 80 MiB file
    f = tmp_path / "t.jsonl"
    calls = [json.dumps({"type": "assistant", "timestamp": iso(T0), "message": {"content": [
        {"type": "tool_use", "id": f"toolu_{i}", "name": "Bash", "input": {}}]}}) + "\n" +
        json.dumps({"type": "user", "timestamp": iso(T0), "message": {"content": [
            {"type": "tool_result", "tool_use_id": f"toolu_{i}", "content": "ok"}]}}) + "\n" for i in range(50)]
    f.write_text("".join(calls) + background_line("bkeep0001", "toolu_bg"))
    scan = compact.scan_tasks(f)
    assert scan.uses == {} and list(scan.tasks) == ["bkeep0001"]


DRAFT_SCREEN = "\n".join(["─" * 40, "❯\xa0half a sente", "─" * 40])


def typing(env, text=DRAFT_SCREEN):
    """The operator's unsent text on the agent's screen ("" clears it)."""
    data = env.fake.state()
    data["sessions"]["s1"]["agents"][0]["screen"] = text
    env.fake.set(data)


def test_a_compact_prompt_waits_for_an_empty_input_box(env):
    cfg = env.config()
    env.agent()
    typing(env)
    run(cfg, T0)
    row = run(cfg, T0 + 61)[0]
    assert row["action"] == "none" and "input box" in row["reason"]
    run(cfg, T0 + 90)
    assert env.prompts() == [] and actions(env).count("input_held") == 1
    typing(env, "")
    assert run(cfg, T0 + 120)[0]["action"] == "prepare"
    assert len(env.prompts()) == 1 and "prepare_failed" not in actions(env)


def test_a_draft_left_for_half_an_hour_raises_one_alarm(env):
    cfg = env.config()
    env.agent()
    typing(env)
    run(cfg, T0)
    for step in range(11):
        run(cfg, T0 + 61 + 240 * step)
    alarms = [a for a in env.alarms_sent if "input box" in a]
    assert len(alarms) == 1 and "reviewer" in alarms[0]


def test_a_continue_prompt_held_by_a_draft_is_sent_later(env):
    cfg = env.config()
    env.write_default_state(T0 - 100)
    env.agent(ctx=600_000, warm=False)
    run(cfg, T0)
    assert run(cfg, T0 + 61)[0]["action"] == "compact"
    env.boundary(T0 + 70, pre=600_000)
    run(cfg, T0 + 80)
    typing(env)
    assert run(cfg, T0 + 90)[0]["action"] == "none"
    assert continues(env) == [] and "continue_failed" not in actions(env)
    typing(env, "")
    assert run(cfg, T0 + 100)[0]["action"] == "continue"
    assert len(continues(env)) == 1


def test_a_resume_after_clear_held_by_a_draft_is_sent_later(env):
    cfg = env.config()
    env.agent()
    run(cfg, T0)
    run(cfg, T0 + 61)
    env.write_default_state(T0 + 70)
    env.ready(T0 + 75, "clear")
    assert run(cfg, T0 + 80)[0]["action"] == "clear"
    env.agent(sid="sid-2", ctx=40_000, updated=T0 + 85)
    typing(env)
    assert run(cfg, T0 + 90)[0]["action"] == "none"
    assert "resume_failed" not in actions(env) and env.prompts()[-1] == "/clear"
    typing(env, "")
    assert run(cfg, T0 + 100)[0]["action"] == "resume"


@pytest.mark.parametrize("status", ["idle", "working"])
def test_a_held_wake_goes_in_as_soon_as_the_box_is_empty(env, status):
    from herdr_kit import inbox
    cfg = env.config(extra="[inbox]\nidle_nudge_minutes = 0\n")
    env.agent(status, ctx=1000)
    typing(env)
    inbox.send("s1/reviewer", "OPEN-045?", sender="herdr-kit", wake=True, system=True)
    run(cfg, T0)
    assert nudges(env) == []
    typing(env, "")
    run(cfg, T0 + 30)
    run(cfg, T0 + 60)
    assert len(nudges(env)) == 1 and inbox.pending("s1", "reviewer") == []


def owe_wake(env, body="OPEN-045?"):
    """A wake that found a draft in the reviewer's input box: owed to the daemon."""
    from herdr_kit import inbox
    typing(env)
    msg, _ = inbox.send("s1/reviewer", body, sender="herdr-kit", wake=True, system=True)
    assert msg["held"] is True


def held_logs(env):
    return [e for e in env.log() if e["action"] == "input_held"]


def entry(env):
    return compact.read_state()["s1/w1:p1"]


def test_an_owed_wake_over_a_draft_is_logged_and_alarmed(env):
    cfg = env.config(extra="[inbox]\nidle_nudge_minutes = 0\n")
    env.agent("idle", ctx=1000)
    owe_wake(env)
    for step in range(9):
        run(cfg, T0 + 240 * step)              # 32 min of ticks with the draft still there
    assert nudges(env) == []
    [held] = held_logs(env)
    assert held["reason"] == "wake: unsent text in the input box" and held["agent"] == "reviewer"
    alarms = [a for a in env.alarms_sent if "input box" in a]
    assert len(alarms) == 1 and "reviewer" in alarms[0] and "wake" in alarms[0]


def test_held_state_is_cleared_after_the_prompt_goes(env):
    cfg = env.config(extra="[inbox]\nidle_nudge_minutes = 0\n")
    env.write_default_state(T0 - 100)
    env.agent(ctx=600_000, warm=False)
    run(cfg, T0)
    assert run(cfg, T0 + 61)[0]["action"] == "compact"
    env.boundary(T0 + 70, pre=600_000)
    run(cfg, T0 + 80)
    typing(env)
    assert run(cfg, T0 + 90)[0]["action"] == "none"            # the continue prompt is held
    typing(env, "")
    assert run(cfg, T0 + 100)[0]["action"] == "continue"
    assert "held" not in entry(env)
    owe_wake(env)                                              # a new draft a minute later: a new input_held
    run(cfg, T0 + 160)
    assert [h["reason"] for h in held_logs(env)] == ["continue: unsent text in the input box",
                                                     "wake: unsent text in the input box"]
    typing(env, "")
    run(cfg, T0 + 170)                                         # the owed wake goes
    assert len(nudges(env)) == 1 and "held" not in entry(env)
    owe_wake(env, "OPEN-045 again?")
    run(cfg, T0 + 230)
    assert len(held_logs(env)) == 3


@pytest.mark.parametrize("keys", [{"enabled": False}, {"dry_run": True}], ids=["disabled", "dry_run"])
def test_owed_wake_goes_with_compact_disabled_and_in_dry_run(env, keys):
    from herdr_kit import inbox
    cfg = env.config(extra="[inbox]\nidle_nudge_minutes = 0\n", **keys)
    env.agent("idle", ctx=1000)
    owe_wake(env)
    run(cfg, T0)
    assert nudges(env) == [] and len(held_logs(env)) == 1
    typing(env, "")
    run(cfg, T0 + 30)
    assert len(nudges(env)) == 1 and inbox.pending("s1", "reviewer") == []
    assert [e for e in env.log() if e["action"] == "inbox_nudge"][0]["reason"] == "held wake"


def test_owed_wake_goes_for_an_excluded_agent(env):
    cfg = env.config(extra='[inbox]\nidle_nudge_minutes = 0\n[[compact.rule]]\nagents = ["reviewer"]\nexclude = true')
    env.agent("idle", ctx=1000)
    owe_wake(env)
    typing(env, "")
    run(cfg, T0)
    assert len(nudges(env)) == 1


def test_owed_wake_waits_out_halt_and_goes_after(env):
    from herdr_kit import inbox
    cfg = env.config(extra="[inbox]\nidle_nudge_minutes = 0\n")
    env.agent("idle", ctx=1000)
    owe_wake(env)
    halt = Path(cfg.compact["halt_file"])
    halt.parent.mkdir(parents=True, exist_ok=True)
    halt.touch()
    typing(env, "")
    read = len([c for c in env.fake.calls() if c["args"][:2] == ["agent", "read"]])
    run(cfg, T0)
    run(cfg, T0 + 30)
    assert env.prompts() == []
    assert len([c for c in env.fake.calls() if c["args"][:2] == ["agent", "read"]]) == read     # not even a look
    assert len(inbox.held("s1", "reviewer")) == 1               # the .held mark stays
    halt.unlink()
    run(cfg, T0 + 60)
    assert len(nudges(env)) == 1 and inbox.held("s1", "reviewer") == []
    run(cfg, T0 + 90)
    assert len(nudges(env)) == 1


def test_an_owed_wake_and_an_idle_nudge_do_not_both_go_in_one_tick(env):
    cfg = env.config(extra=NUDGE)
    env.agent("idle", ctx=1000)
    inbox_message("status?", T0 - 20 * 60)                    # due for an idle nudge
    owe_wake(env)
    typing(env, "")
    run(cfg, T0)
    [prompt] = env.prompts()
    assert "OPEN-045" in prompt and "status?" not in prompt
    run(cfg, T0 + 30)                                         # the idle nudge is put off, not lost
    assert len(env.prompts()) == 2 and "status?" in env.prompts()[1]


def test_a_failed_owed_wake_is_not_nudged_again_in_the_same_tick(env, monkeypatch):
    from herdr_kit import herdr
    cfg = env.config(extra=NUDGE)
    env.agent("idle", ctx=1000)
    inbox_message("OPEN-045 old", T0 - 20 * 60)
    owe_wake(env)
    typing(env, "")
    tries = []

    def broken(*a, **kw):
        tries.append(a)
        raise herdr.HerdrError("herdr agent prompt timed out")
    monkeypatch.setattr(herdr, "prompt", broken)
    run(cfg, T0)
    assert len(tries) == 1 and "inbox_nudge_failed" in actions(env)


@pytest.mark.parametrize("prompt", ["prepare", "continue"])
def test_an_owed_wake_waits_a_tick_after_a_daemon_prompt(env, prompt):
    cfg = env.config(extra="[inbox]\nidle_nudge_minutes = 0\n")
    if prompt == "prepare":
        env.agent()
        run(cfg, T0)
        due = T0 + 61
    else:
        env.write_default_state(T0 - 100)
        env.agent(ctx=600_000, warm=False)
        run(cfg, T0)
        assert run(cfg, T0 + 61)[0]["action"] == "compact"
        env.boundary(T0 + 70, pre=600_000)
        run(cfg, T0 + 80)
        due = T0 + 90
    owe_wake(env)
    typing(env, "")
    before = len(env.prompts())
    assert run(cfg, due)[0]["action"] == prompt
    assert len(env.prompts()) == before + 1 and nudges(env) == []       # the daemon's own prompt only
    assert held_logs(env) == []
    run(cfg, due + 10)
    assert len(nudges(env)) == 1


def test_owed_wake_does_not_wait_for_focus(env):
    cfg = env.config(extra="[inbox]\nidle_nudge_minutes = 0\n", focus_idle_minutes=15)
    env.agent("idle", ctx=1000, focused=True)
    owe_wake(env)
    typing(env, "")
    run(cfg, T0, attached=True, idle=5)          # the operator typed 5 s ago, in the focused pane
    assert len(nudges(env)) == 1


START = 'start_prompts = { "reviewer" = "/rk-start" }'


def owe_start(env, cfg):
    """The start-prompt hook found a draft in the reviewer's input box: the start prompt is owed to the daemon."""
    from herdr_kit import hooks
    typing(env)
    assert hooks.send_start(cfg, "s1", "w1:p1") == "held"


def starts(env):
    return [p for p in env.prompts() if p == "/rk-start"]


def test_the_daemon_sends_an_owed_start_prompt_once_the_box_is_empty(env):
    from herdr_kit import hooks
    cfg = env.config(project_extra=START)
    env.agent("idle", ctx=1000)
    owe_start(env, cfg)
    assert list(hooks.owed_starts("s1")) == ["reviewer"]
    run(cfg, T0)
    assert starts(env) == []
    [held] = held_logs(env)
    assert held["reason"] == "start: unsent text in the input box" and held["agent"] == "reviewer"
    typing(env, "")
    run(cfg, T0 + 30)
    assert starts(env) == ["/rk-start"] and hooks.owed_starts("s1") == {}
    sent = json.loads((hooks.plugin_state_dir() / "start-prompts.json").read_text())
    assert sent["s1/reviewer"]["process"] == "term-1"
    assert "held" not in entry(env)
    [log] = [e for e in env.log() if e["action"] == "start_prompt"]
    assert log["agent"] == "reviewer" and log["text"] == "/rk-start"
    run(cfg, T0 + 60)
    assert starts(env) == ["/rk-start"]


@pytest.mark.parametrize("change", ["process", "agent"])
def test_an_owed_start_prompt_of_a_gone_process_is_dropped(env, change):
    from herdr_kit import hooks
    def pgid(value):
        data = env.fake.state()
        data["sessions"]["s1"]["agents"][0]["pgid"] = value
        env.fake.set(data)
    cfg = env.config(project_extra=START)
    env.agent("idle", ctx=1000)
    pgid(100)
    owe_start(env, cfg)
    typing(env, "")
    if change == "process":
        pgid(101)                                              # a new process: the hook gives it its own prompt
    else:
        env.agent("idle", ctx=1000, name="someone-else")       # the reviewer is gone from the session
    run(cfg, T0)
    assert starts(env) == [] and hooks.owed_starts("s1") == {}
    assert held_logs(env) == []
    assert dropped(env) == [("reviewer", "another process is in the pane" if change == "process"
                             else "the agent is gone from the session")]


def dropped(env):
    return [(e["agent"], e["reason"]) for e in env.log() if e["action"] == "start_prompt_dropped"]


def test_an_owed_start_prompt_survives_a_listing_without_the_agent_s_name(env):
    """Herdr lists the pane without its name after a /clear of the daemon (decide gives it back later in the tick):
    the agent is still there, so its owed start prompt is kept."""
    from herdr_kit import hooks
    cfg = env.config(project_extra=START)
    env.agent("idle", ctx=1000)
    owe_start(env, cfg)
    unnamed = [{"name": None, "pane_id": "w1:p1", "agent": "claude"}]
    assert list(compact.owed_starts("s1", unnamed)) == ["reviewer"]
    assert list(hooks.owed_starts("s1")) == ["reviewer"] and dropped(env) == []
    assert compact.owed_starts("s1", [{"name": "other", "pane_id": "w1:p1", "agent": "claude"}]) == {}
    assert hooks.owed_starts("s1") == {}                       # another agent in that pane: the reviewer is gone
    assert dropped(env) == [("reviewer", "the agent is gone from the session")]


def test_an_owed_start_prompt_goes_after_a_tick_without_the_agent_s_name(env):
    from herdr_kit import hooks
    cfg = env.config(project_extra=START)
    env.agent("idle", ctx=1000)
    owe_start(env, cfg)
    env.agent("idle", ctx=1000, name=None)                     # the same process, its name not listed for a moment
    run(cfg, T0)
    assert starts(env) == [] and list(hooks.owed_starts("s1")) == ["reviewer"]
    env.agent("idle", ctx=1000)
    typing(env, "")
    run(cfg, T0 + 30)
    assert starts(env) == ["/rk-start"] and dropped(env) == []


def test_an_owed_start_prompt_waits_out_a_workspace_list_herdr_did_not_answer(env, monkeypatch):
    from herdr_kit import herdr, hooks
    cfg = env.config(project_extra=START)
    env.agent("idle", ctx=1000)
    owe_start(env, cfg)
    typing(env, "")
    real = herdr.result

    def no_workspaces(session, *args, **kw):
        return {} if args[:2] == ("workspace", "list") else real(session, *args, **kw)
    monkeypatch.setattr(herdr, "result", no_workspaces)
    run(cfg, T0)
    assert starts(env) == [] and list(hooks.owed_starts("s1")) == ["reviewer"]      # unknown project: kept
    monkeypatch.setattr(herdr, "result", real)
    run(cfg, T0 + 30)
    assert starts(env) == ["/rk-start"] and hooks.owed_starts("s1") == {}


def test_an_owed_start_prompt_recorded_by_terminal_goes_when_the_pgid_is_read(env):
    from herdr_kit import hooks
    cfg = env.config(project_extra=START)
    env.agent("idle", ctx=1000)
    owe_start(env, cfg)                                        # the hook could not read the pgid: owed to term-1
    assert hooks.owed_starts("s1")["reviewer"]["process"] == "term-1"
    typing(env, "")
    data = env.fake.state()
    data["sessions"]["s1"]["agents"][0]["pgid"] = 100          # the same process, now read by its pgid
    env.fake.set(data)
    run(cfg, T0)
    assert starts(env) == ["/rk-start"] and hooks.owed_starts("s1") == {}


def test_owed_wake_and_start_prompt_go_once_each(env):
    cfg = env.config(extra="[inbox]\nidle_nudge_minutes = 0\n", project_extra=START)
    env.agent("idle", ctx=1000)
    owe_wake(env)
    owe_start(env, cfg)
    typing(env, "")
    run(cfg, T0)
    sent = env.prompts()
    assert len(sent) == 2 and "OPEN-045" in sent[0] and sent[1] == "/rk-start"       # the wake first
    run(cfg, T0 + 30)
    assert len(env.prompts()) == 2


@pytest.mark.parametrize("keys", [{"enabled": False}, {"dry_run": True}], ids=["disabled", "dry_run"])
def test_an_owed_start_prompt_goes_with_compact_off_and_waits_out_halt(env, keys):
    from herdr_kit import hooks
    cfg = env.config(project_extra=START, **keys)
    env.agent("idle", ctx=1000)
    owe_start(env, cfg)
    typing(env, "")
    halt = Path(cfg.compact["halt_file"])
    halt.parent.mkdir(parents=True, exist_ok=True)
    halt.touch()
    run(cfg, T0)
    assert starts(env) == [] and list(hooks.owed_starts("s1")) == ["reviewer"]
    halt.unlink()
    run(cfg, T0 + 30)
    assert starts(env) == ["/rk-start"]


def test_a_nudge_held_by_a_draft_uses_up_no_try(env):
    cfg = env.config(extra=NUDGE)
    env.agent("idle", ctx=1000)
    inbox_message("OPEN-045?", T0 - 20 * 60)
    typing(env)
    for step in range(10):
        run(cfg, T0 + 200 * step)
    assert nudges(env) == [] and "inbox_nudge_failed" not in actions(env)
    typing(env, "")
    run(cfg, T0 + 2100)
    assert len(nudges(env)) == 1


# --- the copies of messages Claude Code 2.1.352 writes next to them (`api-request-blob`, no timestamp) ----------------

def blob(env, role, content):
    """One such line, as written: the message again, without `timestamp`."""
    env.transcript({"type": "api-request-blob", "hash": "h", "sessionId": "sid-1",
                        "message": {"role": role, "content": content}})


def started_blob(env, text, tool_use_id="toolu_1"):
    blob(env, "user", [{"type": "tool_result", "tool_use_id": tool_use_id, "content": text}])


def test_a_copy_of_a_message_does_not_age_its_background_task(env):
    cfg = env.config(allow_clear=True)
    env.agent(status="working", ctx=600_000)
    text = "Async agent launched successfully.\nagentId: a7d5a8b786eaae76c (internal ID)"
    use_result(env, T0 - 20, text, "toolu_2")
    started_blob(env, text, "toolu_2")
    assert run(cfg, T0)[0]["action"] == "prepare"
    env.write_default_state(T0 + 30)
    env.ready(T0 + 30, mode="clear")
    env.transcript({"type": "system", "subtype": "turn_duration", "timestamp": iso(T0 + 31)})
    row = run(cfg, T0 + 50)[0]
    assert row["action"] == "compact" and "would die on /clear" in row["reason"]
    assert "background_stale" not in actions(env)


def test_a_copy_of_a_message_does_not_bring_a_finished_task_back(env, home):
    text = "Command running in background with ID: bki52gsof. Output is being written to: /tmp/x"
    use_result(env, T0 - 30, text)
    note(env, T0 - 10, "bki52gsof")
    started_blob(env, text)
    assert compact.background_tasks(home / ".claude_x", "sid-1", T0, 180) == ([], [])
