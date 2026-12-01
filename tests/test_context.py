# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from herdr_kit import config, context

NOW = datetime(2026, 10, 8, 20, 0, tzinfo=timezone.utc)


def iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


def record(expires_in, **kw):
    rec = {"schema": 1, "session_id": "s", "model": "claude-opus-5-5", "context_tokens": 180_000,
           "cache": {"ttl_seconds": 3600, "expires_at": iso(NOW + timedelta(seconds=expires_in))},
           "recache_tokens_if_cold": 175_000, "cost": {"next_prompt_warm_usd": 0.1, "next_prompt_cold_usd": 1.2}}
    rec.update(kw)
    return rec


def test_warm_cold_and_cost_now():
    warm = context.evaluate(record(600), NOW, 100_000)
    assert (warm["cache"], warm["expires_in_min"], warm["cost_now_usd"], warm["cold_large"]) == ("warm", 10, 0.1, False)
    cold = context.evaluate(record(-120), NOW, 100_000)
    assert (cold["cache"], cold["expires_in_min"], cold["cost_now_usd"], cold["cold_large"]) == ("cold", -2, 1.2, True)
    assert not context.evaluate(record(-120), NOW, 200_000)["cold_large"]


def test_costs_from_prices_pick_write_price_by_ttl():
    prices = {"cache_read": 0.5, "cache_write_5m": 6.25, "cache_write_1h": 10}
    rec = record(-1, cost={"prices_per_mtok": prices})
    r = context.evaluate(rec, NOW, 100_000)
    assert r["cost_warm_usd"] == 180_000 * 0.5 / 1e6
    assert r["cost_now_usd"] == 175_000 * 10 / 1e6
    rec["cache"]["ttl_seconds"] = 300
    assert context.evaluate(rec, NOW, 100_000)["cost_now_usd"] == 175_000 * 6.25 / 1e6


def test_missing_bad_and_newer_records(tmp_path):
    assert context.read_record(tmp_path, "nope") is None
    assert context.read_record(tmp_path, "../etc") is None
    (tmp_path / "bad.json").write_text("{")
    assert "_error" in context.read_record(tmp_path, "bad")
    (tmp_path / "new.json").write_text(json.dumps({"schema": 2}))
    assert "newer" in context.read_record(tmp_path, "new")["_error"]
    r = context.evaluate(None, NOW, 1)
    assert r["note"] == "no record" and r["cost_now_usd"] is None and not r["cold_large"]


def test_collect_joins_agents_to_records(home, write_config, fake_herdr):
    (home / "api").mkdir()
    state = home / "records"
    state.mkdir()
    write_config(f'''
[context]
state_dir = "{state}"
[[project]]
name = "api"
path = "~/api"
''')
    (state / "sid-1.json").write_text(json.dumps(record(-60)))
    fake_herdr.set({"sessions": {"default": {"running": True, "workspaces": [{"id": "w1", "label": "api", "tabs": [], "panes": []}],
                    "agents": [{"name": "api", "pane_id": "w1:p1", "workspace_id": "w1", "agent_status": "idle",
                                "agent_session": {"value": "sid-1"}},
                               {"name": "api-2", "pane_id": "w1:p2", "workspace_id": "w1", "agent_status": "working"}]}}})
    cfg = config.load()
    rows = context.collect(cfg, cfg.sessions, now=NOW)
    assert [(r["agent"], r["project"], r["cache"], r["cold_large"]) for r in rows] == [
        ("api", "api", "cold", True), ("api-2", "api", None, False)]
    text = context.render(rows, 100_000, False)
    assert "⚠ cold+large" in text and "no record" in text and "$1.20" in text


def test_hq_gets_context_tab_in_every_session(home, write_config):
    write_config('''
[features]
hq = true
''')
    hq = config.load().project("hq")
    assert [(t.label, t.exclusive) for t in hq.tabs] == [("Context", False)]
    assert hq.tabs[0].lazy_command.endswith("context --watch")
    write_config('''
[features]
hq = true
context = false
''')
    assert config.load().project("hq").tabs == []


def test_project_limited_to_sessions(home, write_config):
    for d in ("a", "t"):
        (home / d).mkdir()
    write_config('''
[[session]]
name = "main"
[[session]]
name = "test"
projects = ["t"]
[[project]]
name = "a"
path = "~/a"
[[project]]
name = "t"
path = "~/t"
sessions = ["test"]
''')
    cfg = config.load()
    assert cfg.session("main").projects == ["a"]
    assert cfg.session("test").projects == ["t"]


def test_moved_workspaces(home, write_config):
    (home / "new").mkdir()
    write_config('''
[[project]]
name = "x"
path = "~/new"
''')
    cfg = config.load()
    saved = {"default": [("x", str(home / "old")), ("other", "/tmp")]}
    assert config.moved_workspaces(cfg, saved) == [("default", "x", str(home / "old"))]
    assert config.moved_workspaces(cfg, {"default": [("x", str(home / "new"))]}) == []


def test_reads_context_steward_record_as_released(tmp_path):
    """A record shaped as context-steward-plugin 1.0.0 writes it (offset times, extra fields)."""
    rec = {"schema": 1, "session_id": "s", "updated_at": "2026-10-08T22:01:00+02:00", "project": "api",
           "herdr": {"session": "sandbox", "pane": "%3"}, "model": "claude-opus-5-5", "context_tokens": 400_000,
           "cache": {"ttl_seconds": 3600, "ttl_source": "default", "last_request_at": "2026-10-08T21:30:00+02:00",
                     "expires_at": "2026-10-08T22:30:00+02:00"},
           "recache_tokens_if_cold": 400_000, "turn": {"tokens": 401_000, "cost_usd_weighted": 0.1},
           "cost": {"next_prompt_warm_usd": 0.08, "next_prompt_cold_usd": 3.2, "session_total_usd": 14.3},
           "subagents": [], "started_at": "2026-10-08T20:00:00+02:00", "pid": 123}
    (tmp_path / "s.json").write_text(json.dumps(rec))
    r = context.evaluate(context.read_record(tmp_path, "s"), NOW, 100_000)
    assert (r["cache"], r["expires_in_min"], r["cost_now_usd"]) == ("warm", 30, 0.08)


def test_records_hint(tmp_path):
    missing = tmp_path / "nope"
    assert context.DOC in context.records_hint(missing) and "context-steward-plugin" in context.records_hint(missing)
    assert (Path(__file__).resolve().parents[1] / context.DOC).is_file()      # the hint names a page that exists
    tmp_path.joinpath("x.txt").write_text("")
    assert "no records yet" in context.records_hint(tmp_path)
    tmp_path.joinpath("s.json").write_text("{}")
    assert context.records_hint(tmp_path) is None


def test_render_shows_hint_only_when_no_agent_has_a_record():
    row = {"session": "s", "agent": "a", "project": "p", "status": "idle", **context.evaluate(None, NOW, 1)}
    assert "context-steward" in context.render([row], 100_000, False, hint="install context-steward-plugin")
    assert "context-steward" not in context.render([row], 100_000, False, hint=None)
    warm = {**row, **context.evaluate(record(600), NOW, 1)}
    assert "context-steward" not in context.render([warm], 100_000, False, hint="install context-steward-plugin")


def test_doctor_names_missing_context_records(home, write_config, fake_herdr, capsys):
    from herdr_kit import doctor
    state = home / "records"
    write_config(f'[context]\nstate_dir = "{state}"\n')
    doctor.run()
    out = capsys.readouterr().out
    assert f"- context records: {state} does not exist" in out and "docs/context-records.md" in out
    state.mkdir()
    (state / "s.json").write_text("{}")
    doctor.run()
    assert f"✓ context records in {state}" in capsys.readouterr().out


def test_collect_finds_record_by_pane_after_clear(home, write_config, fake_herdr):
    (home / "api").mkdir()
    state = home / "records"
    state.mkdir()
    write_config(f'''
[context]
state_dir = "{state}"
[[project]]
name = "api"
path = "~/api"
''')
    (state / "first-id.json").write_text(json.dumps(record(600, herdr={"session": "default", "pane": "w1:p1"})))
    fake_herdr.set({"sessions": {"default": {"running": True, "workspaces": [{"id": "w1", "label": "api", "tabs": [], "panes": []}],
                    "agents": [{"name": "api", "pane_id": "w1:p1", "workspace_id": "w1", "agent_status": "idle",
                                "agent_session": {"value": "after-clear-id"}}]}}})
    cfg = config.load()
    assert context.collect(cfg, cfg.sessions, now=NOW)[0]["context_tokens"] == 180_000


PANE = {"session": "default", "pane": "w1:p1"}
TS = NOW.timestamp()


def test_find_record_prefers_live_pane_record_over_nested_run(tmp_path):
    """A nested `claude -p` in the pane makes Herdr report its id; its record ended and names no pane."""
    (tmp_path / "nested.json").write_text(json.dumps(record(-3000, session_id="nested", context_tokens=5_500,
                                                            updated_at=iso(NOW - timedelta(hours=1)),
                                                            ended_at=iso(NOW - timedelta(hours=1)))))
    (tmp_path / "real.json").write_text(json.dumps(record(600, session_id="real", context_tokens=307_000,
                                                          updated_at=iso(NOW - timedelta(minutes=3)), herdr=PANE)))
    rec = context.find_record(tmp_path, "nested", "default", "w1:p1", now=TS)
    assert rec["context_tokens"] == 307_000 and context.conversation_id(rec, "nested") == "real"
    # the same without ended_at: a record that names no pane still loses to the pane's newer live record
    (tmp_path / "nested.json").write_text(json.dumps(record(-3000, session_id="nested", context_tokens=5_500,
                                                            updated_at=iso(NOW - timedelta(hours=1)))))
    assert context.find_record(tmp_path, "nested", "default", "w1:p1", now=TS)["session_id"] == "real"


def test_find_record_keeps_a_consistent_id_record(tmp_path):
    (tmp_path / "cur.json").write_text(json.dumps(record(600, session_id="cur", context_tokens=200_000,
                                                         updated_at=iso(NOW - timedelta(minutes=10)), herdr=PANE)))
    (tmp_path / "other.json").write_text(json.dumps(record(600, session_id="other", context_tokens=9_000,
                                                           updated_at=iso(NOW), herdr=PANE)))
    rec = context.find_record(tmp_path, "cur", "default", "w1:p1", now=TS)
    assert rec["session_id"] == "cur" and context.conversation_id(rec, "cur") == "cur"
    # an ended id record with no newer live pane record stays as it is ("record ended")
    (tmp_path / "other.json").unlink()
    (tmp_path / "cur.json").write_text(json.dumps(record(600, session_id="cur", updated_at=iso(NOW),
                                                         ended_at=iso(NOW), herdr=PANE)))
    assert context.ended(context.find_record(tmp_path, "cur", "default", "w1:p1", now=TS))


def test_find_record_prefers_pane_record_even_when_older_than_the_nested_one(tmp_path):
    """Right after a nested run ends the parent is mid-turn: its record is older than the child's."""
    (tmp_path / "child.json").write_text(json.dumps(record(600, session_id="child", context_tokens=5_500,
                                                           updated_at=iso(NOW), ended_at=iso(NOW))))
    (tmp_path / "parent.json").write_text(json.dumps(record(600, session_id="parent", context_tokens=307_000,
                                                            updated_at=iso(NOW - timedelta(minutes=2)), herdr=PANE)))
    assert context.find_record(tmp_path, "child", "default", "w1:p1", now=TS)["session_id"] == "parent"


def test_find_record_ignores_an_old_pane_record(tmp_path):
    """A live pane record older than PANE_RECORD_MAX_AGE, or without a readable updated_at, does not replace."""
    (tmp_path / "cur.json").write_text(json.dumps(record(600, session_id="cur", updated_at=iso(NOW), ended_at=iso(NOW))))
    old = NOW - timedelta(seconds=context.PANE_RECORD_MAX_AGE + 60)
    (tmp_path / "old.json").write_text(json.dumps(record(600, session_id="old", updated_at=iso(old), herdr=PANE)))
    assert context.ended(context.find_record(tmp_path, "cur", "default", "w1:p1", now=TS))
    (tmp_path / "old.json").write_text(json.dumps(record(600, session_id="old", updated_at="?", herdr=PANE)))
    assert context.ended(context.find_record(tmp_path, "cur", "default", "w1:p1", now=TS))


def test_pane_index_compares_parsed_times(tmp_path):
    (tmp_path / "a.json").write_text(json.dumps(record(600, session_id="a", updated_at="2026-10-08T20:00:11Z", herdr=PANE)))
    (tmp_path / "b.json").write_text(json.dumps(record(600, session_id="b", updated_at="2026-10-08T20:00:11.5Z", herdr=PANE)))
    assert context.pane_index(tmp_path)[("default", "w1:p1")]["session_id"] == "b"


def test_collect_sizes_agent_from_pane_record_despite_nested_run(home, write_config, fake_herdr):
    (home / "api").mkdir()
    state = home / "records"
    state.mkdir()
    write_config(f'''
[context]
state_dir = "{state}"
[[project]]
name = "api"
path = "~/api"
''')
    (state / "nested.json").write_text(json.dumps(record(-3000, session_id="nested", context_tokens=5_500,
                                                         updated_at=iso(NOW - timedelta(hours=1)),
                                                         ended_at=iso(NOW - timedelta(hours=1)))))
    (state / "real.json").write_text(json.dumps(record(600, session_id="real", context_tokens=307_000,
                                                       updated_at=iso(NOW - timedelta(minutes=3)), herdr=PANE)))
    fake_herdr.set({"sessions": {"default": {"running": True, "workspaces": [{"id": "w1", "label": "api", "tabs": [], "panes": []}],
                    "agents": [{"name": "api", "pane_id": "w1:p1", "workspace_id": "w1", "agent_status": "idle",
                                "agent_session": {"value": "nested"}}]}}})
    cfg = config.load()
    row = context.collect(cfg, cfg.sessions, now=NOW)[0]
    assert (row["context_tokens"], row["session_id"], row["note"]) == (307_000, "real", "")


def test_conversation_id_of_a_record_that_replaced_a_nested_run(home, tmp_path):
    (tmp_path / "nested.json").write_text(json.dumps(record(600, session_id="nested", updated_at=iso(NOW),
                                                            ended_at=iso(NOW))))
    (tmp_path / "real.json").write_text(json.dumps(record(600, session_id="real", conversation_id="conv",
                                                          updated_at=iso(NOW - timedelta(minutes=2)), herdr=PANE)))
    rec = context.find_record(tmp_path, "nested", "default", "w1:p1", now=TS)
    assert context.conversation_id(rec, "nested") == "conv"
    for bad in ("", "../x", ".x", 7, None):          # not a usable id: the record's session_id
        assert context.conversation_id({**rec, "conversation_id": bad}, "nested") == "real"
    # on the normal path the record's conversation_id is used too; equal to Herdr's id nothing changes
    assert context.conversation_id(context.find_record(tmp_path, "real", "default", "w1:p1", now=TS), "real") == "conv"
    assert context.conversation_id({"session_id": "real", "conversation_id": "conv"}, "conv") == "conv"
    assert context.conversation_id({"session_id": "real"}, "after-clear") == "after-clear"
    assert context.conversation_id({"_error": "x", "conversation_id": "conv"}, "sid") == "sid"


def test_conversation_id_picks_the_candidate_with_the_newest_transcript(home):
    """Right after /clear Herdr reports the new id while the record still names the old conversation."""
    cdir = home / ".claude_x"

    def tx(sid, minutes_ago):
        transcript(cdir / "projects" / "-api" / f"{sid}.jsonl", [], mtime=NOW - timedelta(minutes=minutes_ago))

    rec = {"session_id": "start", "conversation_id": "old"}
    assert context.conversation_id(rec, "new", [cdir]) == "old"          # no transcript for either: the record's
    tx("new", 1)
    assert context.conversation_id(rec, "new", [cdir]) == "new"          # only Herdr's id has a transcript
    tx("old", 5)
    assert context.conversation_id(rec, "new", [cdir]) == "new"          # Herdr's id written last
    tx("old", 0)
    assert context.conversation_id(rec, "new", [cdir]) == "old"          # the record's id written last
    tx("new", 0)
    assert context.conversation_id(rec, "new", [cdir]) == "old"          # a tie: the record's
    # a nested run's id is never a candidate, however fresh its transcript
    tx("nested", -1)
    assert context.conversation_id({**rec, "_instead_of": "nested"}, "nested", [cdir]) == "old"
    assert context.conversation_id({"session_id": "start", "_instead_of": "nested"}, "nested", [cdir]) == "start"


def test_collect_reads_the_transcript_of_conversation_id(home, write_config, fake_herdr):
    (home / "api").mkdir()
    state = home / "records"
    state.mkdir()
    write_config(f'''
[context]
state_dir = "{state}"
[[project]]
name = "api"
path = "~/api"
''')
    (state / "nested.json").write_text(json.dumps(record(-3000, session_id="nested", context_tokens=5_500,
                                                         updated_at=iso(NOW - timedelta(hours=1)),
                                                         ended_at=iso(NOW - timedelta(hours=1)))))
    (state / "real.json").write_text(json.dumps(record(-60, session_id="real", conversation_id="conv",
                                                       context_tokens=319_000, updated_at=iso(NOW - timedelta(minutes=30)),
                                                       herdr=PANE)))
    projects = home / ".claude" / "projects" / "-api"
    transcript(projects / "conv.jsonl", [boundary(NOW - timedelta(minutes=10))], mtime=NOW - timedelta(minutes=10))
    transcript(projects / "real.jsonl", [turn(NOW - timedelta(days=2))], mtime=NOW - timedelta(days=2))
    fake_herdr.set({"sessions": {"default": {"running": True, "workspaces": [{"id": "w1", "label": "api", "tabs": [], "panes": []}],
                    "agents": [{"name": "api", "pane_id": "w1:p1", "workspace_id": "w1", "agent_status": "idle",
                                "agent_session": {"value": "nested"}}]}}})
    cfg = config.load()
    row = context.collect(cfg, cfg.sessions, now=NOW)[0]
    assert (row["session_id"], row["context_tokens"], row["last_compact"]["post"]) == ("conv", 42_000, 42_000)


# --- transcript: a compact after the record, a stale record -------------------------------------------------------

def turn(at, tokens=300_000, sidechain=False):
    return {"type": "assistant", "timestamp": iso(at), "isSidechain": sidechain,
            "message": {"usage": {"input_tokens": 10, "cache_read_input_tokens": tokens, "cache_creation_input_tokens": 0}}}


def boundary(at, pre=319_000, post=42_000, trigger="auto"):
    return {"type": "system", "subtype": "compact_boundary", "timestamp": iso(at), "content": "Conversation compacted",
            "compactMetadata": {"trigger": trigger, "preTokens": pre, "postTokens": post}}


def transcript(path, entries, filler=0, mtime=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    pad = json.dumps({"type": "user", "message": {"content": "x" * 900}}) + "\n"
    with open(path, "w") as fh:
        for e in entries:
            fh.write(json.dumps(e) + "\n")
        fh.write(pad * filler)
    if mtime is not None:
        import os
        os.utime(path, (mtime.timestamp(), mtime.timestamp()))
    return path


PRICES = {"cache_read": 0.5, "cache_write_5m": 6.25, "cache_write_1h": 10}


def test_compact_after_the_record_resizes_the_row(tmp_path):
    """Regression: an auto-compact after the last record and with no turn since showed 319k cold+large."""
    rec = record(-60, context_tokens=319_000, recache_tokens_if_cold=319_000, updated_at=iso(NOW - timedelta(minutes=30)),
                 cost={"prices_per_mtok": PRICES})
    path = transcript(tmp_path / "t.jsonl", [turn(NOW - timedelta(minutes=31)), turn(NOW - timedelta(minutes=30), sidechain=True),
                                             boundary(NOW - timedelta(minutes=10))])
    tail = context.transcript_tail(path)
    assert tail["boundary"] == {"trigger": "auto", "at": iso(NOW - timedelta(minutes=10)), "pre": 319_000, "post": 42_000}
    assert context.evaluate(rec, NOW, 200_000)["cold_large"]            # the record alone: the bug
    r = context.evaluate(rec, NOW, 200_000, tail)
    assert (r["context_tokens"], r["recache_tokens"], r["cache"], r["cold_large"], r["stale"]) == (42_000, 42_000, "cold", False, False)
    assert r["cost_now_usd"] == r["cost_cold_usd"] == 42_000 * 10 / 1e6 and r["cost_warm_usd"] == 42_000 * 0.5 / 1e6
    assert r["last_compact"] == {"trigger": "auto", "at": iso(NOW - timedelta(minutes=10)), "pre": 319_000, "post": 42_000,
                                 "source": "transcript"}
    assert context.evaluate(rec, NOW, 40_000, tail)["cold_large"]       # re-evaluated on the new size
    text = context.compact_text(r["last_compact"])
    assert text == f"auto {(NOW - timedelta(minutes=10)).astimezone():%H:%M} 319k→42k"
    row = {"session": "s", "agent": "a", "project": "p", "status": "idle", **r, "compact": text}
    out = context.render([row], 200_000, False)
    assert "42k" in out and "319k→42k" in out and "cold+large" not in out


def test_compact_without_prices_scales_the_records_cold_cost_and_unknown_post(tmp_path):
    rec = record(-60, updated_at=iso(NOW - timedelta(minutes=30)))      # cold $1.20 for 175k, no prices
    path = transcript(tmp_path / "t.jsonl", [boundary(NOW - timedelta(minutes=5), post=35_000)])
    r = context.evaluate(rec, NOW, 100_000, context.transcript_tail(path))
    assert abs(r["cost_now_usd"] - 1.2 * 35_000 / 175_000) < 1e-9
    path = transcript(tmp_path / "u.jsonl", [boundary(NOW - timedelta(minutes=5), post=None)])
    r = context.evaluate(rec, NOW, 100_000, context.transcript_tail(path))
    assert r["context_tokens"] is None and not r["cold_large"] and "size unknown" in r["note"]


def test_compact_older_than_the_last_turn_or_record_changes_nothing(tmp_path):
    rec = record(600, updated_at=iso(NOW - timedelta(minutes=1)))
    base = context.evaluate(rec, NOW, 100_000)
    # a turn after the boundary sized the context again
    path = transcript(tmp_path / "t.jsonl", [boundary(NOW - timedelta(minutes=20)), turn(NOW - timedelta(minutes=2))],
                      mtime=NOW - timedelta(minutes=2))
    tail = context.transcript_tail(path)
    assert tail["boundary"] is None
    assert context.evaluate(rec, NOW, 100_000, tail) == base
    # the record was written after the boundary
    path = transcript(tmp_path / "u.jsonl", [boundary(NOW - timedelta(minutes=20))], mtime=NOW - timedelta(minutes=20))
    assert context.evaluate(rec, NOW, 100_000, context.transcript_tail(path)) == base


def test_tail_of_a_large_transcript_widens_its_window_up_to_a_limit(tmp_path, monkeypatch):
    path = transcript(tmp_path / "big.jsonl", [turn(NOW - timedelta(hours=2)), boundary(NOW - timedelta(minutes=10))],
                      filler=20_000)                                     # ~18 MB of turns without usage after it
    assert path.stat().st_size > 16 << 20
    reads = []
    real_open = open

    def counting_open(*a, **kw):
        fh = real_open(*a, **kw)
        read = fh.read

        def counted(n=-1):
            data = read(n)
            reads.append(len(data))
            return data
        fh.read = counted
        return fh
    monkeypatch.setattr("builtins.open", counting_open)
    tail = context.transcript_tail(path, start=64 << 10, limit=32 << 20)
    assert tail["boundary"]["post"] == 42_000
    assert len(reads) > 1 and reads[0] == 64 << 10                      # began at the end, widened
    reads.clear()
    tail = context.transcript_tail(path, start=64 << 10, limit=1 << 20)
    assert tail["boundary"] is None and max(reads) <= 1 << 20           # never reads past the limit
    small = transcript(tmp_path / "small.jsonl", [boundary(NOW - timedelta(minutes=1))])
    assert context.transcript_tail(small, start=8)["boundary"]["post"] == 42_000   # a window that starts mid-line


def test_tail_is_reread_only_when_the_transcript_changes(tmp_path, monkeypatch):
    path = transcript(tmp_path / "t.jsonl", [turn(NOW - timedelta(hours=1)), boundary(NOW - timedelta(minutes=5))])
    assert context.transcript_tail(path)["boundary"]["post"] == 42_000
    reads = []
    monkeypatch.setattr(context, "_read_tail", lambda *a: reads.append(1) or {"mtime": 0, "boundary": None})
    first = context.transcript_tail(path)
    first["boundary"]["post"] = 1                                       # a caller's change does not reach the cache
    monkeypatch.setattr("builtins.open", lambda *a, **kw: reads.append("open"))
    assert context.transcript_tail(path)["boundary"]["post"] == 42_000 and reads == []   # same size and mtime: no read
    monkeypatch.undo()
    monkeypatch.setattr(context, "_read_tail", lambda *a: reads.append(1) or {"mtime": 0, "boundary": None})
    with open(path, "a") as fh:
        fh.write(json.dumps(turn(NOW)) + "\n")
    assert context.transcript_tail(path)["boundary"] is None and reads == [1]


def test_stale_record_is_flagged(tmp_path):
    rec = record(600, updated_at=iso(NOW - timedelta(hours=2)))
    path = transcript(tmp_path / "t.jsonl", [turn(NOW - timedelta(hours=2))], mtime=NOW - timedelta(minutes=1))
    r = context.evaluate(rec, NOW, 100_000, context.transcript_tail(path))
    assert r["stale"] and r["context_tokens"] == 180_000                 # flagged, not replaced
    row = {"session": "s", "agent": "a", "project": "p", "status": "idle", **r}
    assert "⚠ stale record" in context.render([row], 100_000, False)
    fresh = transcript(tmp_path / "u.jsonl", [turn(NOW - timedelta(hours=2))], mtime=NOW - timedelta(hours=2) + timedelta(minutes=5))
    assert not context.evaluate(rec, NOW, 100_000, context.transcript_tail(fresh))["stale"]


def test_collect_reads_the_transcript_and_picks_the_newest_compact(home, write_config, fake_herdr):
    from herdr_kit import compact
    (home / "api").mkdir()
    state = home / "records"
    state.mkdir()
    write_config(f'''
[context]
state_dir = "{state}"
[compact]
enabled = true
[[project]]
name = "api"
path = "~/api"
''')
    now = datetime.now(timezone.utc)
    (state / "sid-1.json").write_text(json.dumps(record(-60, context_tokens=319_000, recache_tokens_if_cold=319_000,
                                                        updated_at=iso(now - timedelta(minutes=30)))))
    transcript(home / ".claude" / "projects" / "-api" / "sid-1.jsonl", [boundary(now - timedelta(minutes=10))])
    fake_herdr.set({"sessions": {"default": {"running": True, "workspaces": [{"id": "w1", "label": "api", "tabs": [], "panes": []}],
                    "agents": [{"name": "api", "pane_id": "w1:p1", "workspace_id": "w1", "agent_status": "idle",
                                "agent_session": {"value": "sid-1"}}]}}})
    cfg = config.load()
    [row] = context.collect(cfg, cfg.sessions, now=now)
    assert row["context_tokens"] == 42_000 and row["last_compact"]["trigger"] == "auto"
    assert "auto " in row["compact"] and "319k→42k" in row["compact"]
    # the daemon's own compact, verified after that boundary, is the newer one
    with compact.state() as data:
        data["default/w1:p1"] = {"sid": "sid-1", "agent": "api", "last": {"action": "verified", "at": now.timestamp() - 60,
                                                                         "ctx_before": 300_000, "ctx_after": 40_000}}
    [row] = context.collect(cfg, cfg.sessions, now=now)
    assert "done " in row["compact"] and "300k→40k" in row["compact"] and "auto" not in row["compact"]


def test_records_own_compact_field_wins_over_the_transcript(tmp_path):
    """A writer may report the compact itself (`compact`); newer than the last usage, it is used as is."""
    at = NOW - timedelta(minutes=10)
    rec = record(-60, context_tokens=319_000, recache_tokens_if_cold=319_000, updated_at=iso(at),
                 cost={"prices_per_mtok": PRICES},
                 compact={"trigger": "manual", "at": iso(at), "pre_tokens": 319_000, "post_tokens": 50_000})
    rec["cache"]["last_request_at"] = iso(NOW - timedelta(minutes=30))
    other = transcript(tmp_path / "t.jsonl", [boundary(at, post=42_000)])     # the transcript says otherwise
    r = context.evaluate(rec, NOW, 200_000, context.transcript_tail(other))
    assert r["context_tokens"] == 50_000 and r["cache"] == "cold" and r["cost_now_usd"] == 50_000 * 10 / 1e6
    assert r["last_compact"] == {"trigger": "manual", "at": iso(at), "pre": 319_000, "post": 50_000, "source": "record"}
    assert context.compact_text(r["last_compact"]).startswith("manual ")
    rec["compact"]["trigger"] = "plugin"                                # a compact a plugin asked for
    assert context.compact_text(context.evaluate(rec, NOW, 200_000)["last_compact"]).startswith("plugin ")
    rec["compact"]["trigger"] = "manual"
    del rec["cache"]["last_request_at"]                                 # no last usage: the field is not valid
    assert context.record_compact(rec) is None
    rec["updated_at"] = iso(NOW - timedelta(minutes=30))                # the transcript fallback decides instead
    assert context.evaluate(rec, NOW, 200_000, context.transcript_tail(other))["last_compact"]["source"] == "transcript"
    # a turn after the compact (last_request_at newer): the record's size stands; the transcript decides alone
    rec["cache"]["last_request_at"] = iso(NOW - timedelta(minutes=2))
    rec["updated_at"] = iso(NOW - timedelta(minutes=2))
    assert context.record_compact(rec) is None
    newer = transcript(tmp_path / "u.jsonl", [boundary(at), turn(NOW - timedelta(minutes=2))], mtime=NOW - timedelta(minutes=2))
    r = context.evaluate(rec, NOW, 200_000, context.transcript_tail(newer))
    assert r["context_tokens"] == 319_000 and r["last_compact"] is None


def test_collect_skips_the_transcript_when_the_record_reports_the_compact(home, write_config, fake_herdr, monkeypatch):
    (home / "api").mkdir()
    state = home / "records"
    state.mkdir()
    write_config(f'''
[context]
state_dir = "{state}"
[[project]]
name = "api"
path = "~/api"
''')
    rec = record(-60, updated_at=iso(NOW - timedelta(minutes=5)),
                 compact={"trigger": "auto", "at": iso(NOW - timedelta(minutes=5)), "pre_tokens": 300_000, "post_tokens": 30_000})
    rec["cache"]["last_request_at"] = iso(NOW - timedelta(minutes=40))
    (state / "sid-1.json").write_text(json.dumps(rec))
    transcript(home / ".claude" / "projects" / "-api" / "sid-1.jsonl", [boundary(NOW - timedelta(minutes=5))])
    monkeypatch.setattr(context, "transcript_tail", lambda *a, **kw: pytest.fail("transcript read"))
    fake_herdr.set({"sessions": {"default": {"running": True, "workspaces": [{"id": "w1", "label": "api", "tabs": [], "panes": []}],
                    "agents": [{"name": "api", "pane_id": "w1:p1", "workspace_id": "w1", "agent_status": "idle",
                                "agent_session": {"value": "sid-1"}}]}}})
    cfg = config.load()
    [row] = context.collect(cfg, cfg.sessions, now=NOW)
    assert row["context_tokens"] == 30_000 and row["last_compact"]["source"] == "record"
    assert "300k→30k" in row["compact"]


def test_context_sorts_every_coordinator_first(home, write_config, fake_herdr):
    """`hq` and `hq-<pool>` both come before the ordinary projects of a session (not only the project named `hq`)."""
    (home / "alpha").mkdir()
    write_config(f'''
[features]
hq = true
[[profile]]
name = "pd"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_d" }}
[[profile]]
name = "pw"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_w" }}
[[pool]]
name = "work"
hq = true
[[session]]
name = "sd"
profile = "pd"
[[session]]
name = "sw"
profile = "pw"
[[project]]
name = "alpha"
path = "{home}/alpha"
''')
    cfg = config.load()
    assert {p.name for p in cfg.hq_projects()} == {"hq", "hq-work"}
    agents = [{"name": n, "pane_id": f"w{i}:p1", "workspace_id": f"w{i}", "agent_status": "idle"}
              for i, n in enumerate(("alpha", "hq-work", "hq"))]
    fake_herdr.set({"sessions": {"sw": {"running": True, "agents": agents, "workspaces": [
        {"id": f"w{i}", "label": n, "tabs": [], "panes": []} for i, n in enumerate(("alpha", "hq-work", "hq"))]}}})
    rows = context.collect(cfg, [cfg.session("sw")], now=NOW)
    assert [r["project"] for r in rows] == ["hq", "hq-work", "alpha"]
