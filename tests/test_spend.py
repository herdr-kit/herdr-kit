# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk usage --breakdown`: where a week of model calls went, read from the Claude Code transcripts of every profile,
weighted by list price, and compared with a saved baseline."""
import json
import os
import types
from pathlib import Path

import pytest

from herdr_kit import cli, spend

NOW = 1_800_000_000
DAY = 86400
NO_CONFIG = types.SimpleNamespace(pools=["default"], sessions=[], session=lambda name: None)     # what `hk usage` asks of a config: one pool, no wall


def iso(t):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def call(mid, t, model="claude-opus-5-5", read=0, write=0, write_1h=0, out=0, inp=0):
    usage = {"input_tokens": inp, "cache_creation_input_tokens": write, "cache_read_input_tokens": read,
             "output_tokens": out, "cache_creation": {"ephemeral_1h_input_tokens": write_1h}}
    return {"type": "assistant", "timestamp": iso(t), "message": {"id": mid, "model": model, "usage": usage}}


def user(text, t):
    return {"type": "user", "timestamp": iso(t), "message": {"role": "user", "content": text}}


def transcript(path, *lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(x) + "\n" for x in lines))
    os.utime(path, (NOW, NOW))  # scan skips files untouched since the window opened
    return path


@pytest.fixture
def profiles(tmp_path):
    a, b = tmp_path / ".claude_a", tmp_path / ".claude_b"
    proj = "-Users-x-projects-acme"
    transcript(a / "projects" / proj / "s1.jsonl",
               user("napraw test", NOW - 3600),
               call("m1", NOW - 3500, read=1_000_000, out=1000),
               call("m1", NOW - 3500, read=1_000_000, out=1000),  # the same call split per content block
               user('Another Claude session sent a message:\n<cross-session-message from="uds:/tmp/x.sock">hej',
                    NOW - 1800),
               call("m2", NOW - 1700, read=300_000),
               call("old", NOW - 9 * DAY, read=9_000_000))
    sub = transcript(a / "projects" / proj / "s1" / "subagents" / "agent-1.jsonl",
                     call("m3", NOW - 3400, model="claude-sonnet-5-5", write=100_000, write_1h=100_000))
    sub.with_suffix(".meta.json").write_text(json.dumps({"agentType": "general-purpose", "model": "opus"}))
    transcript(b / "projects" / "-Users-x-hq" / "s2.jsonl",
               user("<task-notification>\n<task-id>t</task-id>", NOW - 600),
               call("m4", NOW - 500, read=200_000, inp=10, model="<synthetic>"),
               call("m5", NOW - 400, read=200_000))
    return [str(a), str(b)]


def test_weight_uses_5_5_list_prices():
    M = 1_000_000
    assert spend.weight("claude-opus-5-5", {"cache_read_input_tokens": M}) == pytest.approx(0.20)
    assert spend.weight("claude-sonnet-5-5", {"cache_read_input_tokens": M}) == pytest.approx(0.10)
    assert spend.weight("claude-opus-5-5", {"output_tokens": M}) == pytest.approx(20)
    one_hour = {"cache_creation_input_tokens": M, "cache_creation": {"ephemeral_1h_input_tokens": M}}
    assert spend.weight("claude-opus-5-5", one_hour) == pytest.approx(8)
    assert spend.weight("claude-opus-5-5", {"cache_creation_input_tokens": M}) == pytest.approx(5)
    assert spend.weight("claude-haiku-5-5", {"cache_read_input_tokens": 50_000}) == pytest.approx(0.0005)
    assert spend.weight("claude-haiku-5-5", {"cache_read_input_tokens": 200_000}) == pytest.approx(0.01)
    assert spend.weight("claude-fable-5-1", {"output_tokens": M}) == pytest.approx(50)
    assert spend.weight("mystery", {"output_tokens": M}) == pytest.approx(10)


def test_scan_dedupes_calls_skips_synthetic_and_old_ones(profiles):
    calls = spend.scan(profiles, since=NOW - 7 * DAY, until=NOW)
    assert sorted(c.mid for c in calls) == ["m1", "m2", "m3", "m5"]


def test_scan_labels_each_call(profiles):
    by = {c.mid: c for c in spend.scan(profiles, since=NOW - 7 * DAY, until=NOW)}
    assert (by["m1"].profile, by["m1"].project, by["m1"].agent, by["m1"].trigger) == \
        ("claude_a", "acme", "main", "prompt")
    assert by["m2"].trigger == "cross-session message"
    assert (by["m3"].agent, by["m3"].trigger, by["m3"].project) == ("general-purpose", "subagent", "acme")
    assert by["m5"].trigger == "task notification"
    assert by["m1"].context == 1_000_000


def test_breakdown_shares_sum_to_100(profiles):
    report = spend.breakdown(spend.scan(profiles, since=NOW - 7 * DAY, until=NOW), days=7)
    for dim in ("model", "profile", "project", "agent", "spawn", "trigger", "context"):
        assert sum(report[dim].values()) == pytest.approx(100, abs=0.2), dim
    assert report["calls"] == 4
    assert report["per_day"] == pytest.approx(report["total"] / 7)
    assert report["context"]["≥ 900k"] > 0


def test_spawn_shows_requested_model(profiles):
    spawn = spend.breakdown(spend.scan(profiles, since=NOW - 7 * DAY, until=NOW), 7)["spawn"]
    assert "general-purpose ← opus" in spawn and "main" in spawn


def test_spawn_without_requested_model_says_default(profiles, tmp_path):
    transcript(tmp_path / ".claude_a" / "projects" / "-Users-x-projects-acme" / "s1" / "subagents" / "agent-3.jsonl",
               call("m6", NOW - 3300, model="claude-sonnet-5-5", read=1000))
    (tmp_path / ".claude_a" / "projects" / "-Users-x-projects-acme" / "s1" / "subagents"
     / "agent-3.meta.json").write_text(json.dumps({"agentType": "Explore"}))
    spawn = spend.breakdown(spend.scan(profiles, since=NOW - 7 * DAY, until=NOW), 7)["spawn"]
    assert "Explore ← default" in spawn


def test_spawn_without_meta_is_unknown(profiles, tmp_path):
    transcript(tmp_path / ".claude_a" / "projects" / "-Users-x-projects-acme" / "s1" / "subagents" / "agent-2.jsonl",
               call("m7", NOW - 3300, model="claude-sonnet-5-5", read=1000))
    calls = spend.scan(profiles, since=NOW - 7 * DAY, until=NOW)
    assert "subagent ← ?" in spend.breakdown(calls, 7)["spawn"]
    assert "m7" in {c.mid for c in calls}


def test_baseline_round_trip_and_change(profiles, tmp_path):
    calls = spend.scan(profiles, since=NOW - 7 * DAY, until=NOW)
    report = spend.breakdown(calls, days=7)
    path = tmp_path / "baseline.json"
    spend.save_baseline(report, path)
    half = dict(report, per_day=report["per_day"] / 2)
    assert spend.change(half, spend.load_baseline(path)) == pytest.approx(-50)
    assert spend.change(half, None) is None


def test_cli_breakdown_json(profiles, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(spend, "config_dirs", lambda cfg: profiles)
    monkeypatch.setattr(spend.time, "time", lambda: NOW)
    monkeypatch.setenv("HERDR_KIT_USAGE_DIR", str(tmp_path / "usage"))
    monkeypatch.setattr(cli, "load", lambda **kw: NO_CONFIG)
    assert cli.main(["usage", "--breakdown", "--json", "--save-baseline"]) in (0, None)
    out = json.loads(capsys.readouterr().out)
    assert out["calls"] == 4 and out["change_pct"] is None
    assert Path(tmp_path / "usage" / "baseline.json").exists()


def test_a_list_prompt_is_classified_by_its_first_text_block_and_a_tool_result_inherits():
    assert spend._trigger([{"type": "image"}, {"type": "text", "text": "co tu widać?"}]) == "prompt"
    assert spend._trigger([{"type": "text", "text": "Another Claude session sent a message: x"}]) == \
        "cross-session message"
    assert spend._trigger([{"type": "tool_result", "content": "ok"}]) is None


def test_messages_that_arrive_mid_turn_are_counted_apart(tmp_path):
    cdir = tmp_path / ".claude_a"
    transcript(cdir / "projects" / "-Users-x-projects-acme" / "s.jsonl",
               user("Another Claude session sent a message: a", NOW - 100),
               call("m1", NOW - 90, read=1000),
               {"type": "user", "timestamp": iso(NOW - 80), "message": {"role": "user", "content": [
                   {"type": "tool_result", "content": "Another Claude session sent a message while you were working"}]}},
               call("m2", NOW - 70, read=1000))
    calls = spend.scan([str(cdir)], since=NOW - DAY, until=NOW)
    report = spend.breakdown(calls, days=1)
    assert report["messages"] == {"woke a turn": 1, "arrived mid-turn": 1}
    assert report["first"] == iso(NOW - 90)[:16] and report["last"] == iso(NOW - 70)[:16]


def test_days_must_be_at_least_one():
    with pytest.raises(SystemExit):
        cli.main(["usage", "--breakdown", "--days", "0"])


def _saved_baseline(profiles, tmp_path, monkeypatch, **extra):
    monkeypatch.setattr(spend, "config_dirs", lambda cfg: profiles)
    monkeypatch.setattr(spend.time, "time", lambda: NOW)
    monkeypatch.setenv("HERDR_KIT_USAGE_DIR", str(tmp_path / "usage"))
    monkeypatch.setattr(cli, "load", lambda **kw: NO_CONFIG)
    report = spend.breakdown(spend.scan(profiles, since=NOW - 7 * DAY, until=NOW), 7)
    path = spend.baseline_path()
    spend.save_baseline(dict(report, **extra), path)
    return report, path


def test_saved_baseline_carries_the_price_tag(profiles, tmp_path, monkeypatch):
    _, path = _saved_baseline(profiles, tmp_path, monkeypatch)
    assert json.loads(path.read_text())["prices"] == spend.PRICES == "5.5"


def test_change_is_none_for_an_untagged_or_other_priced_baseline(profiles):
    report = spend.breakdown(spend.scan(profiles, since=NOW - 7 * DAY, until=NOW), 7)
    assert spend.change(report, {"per_day": 100.0}) is None
    assert spend.change(report, {"per_day": 100.0, "prices": "5.4"}) is None
    assert spend.change(report, {"per_day": 100.0, "prices": "5.5"}) is not None


def test_usage_says_the_baseline_is_stale(profiles, tmp_path, monkeypatch, capsys):
    _, path = _saved_baseline(profiles, tmp_path, monkeypatch)
    old = json.loads(path.read_text())
    del old["prices"]
    path.write_text(json.dumps(old))
    cli.main(["usage", "--breakdown"])
    out = capsys.readouterr().out
    assert "baseline was priced with older prices; run hk usage --rebaseline" in out
    assert "against the baseline" not in out
    cli.main(["usage", "--breakdown", "--json"])
    j = json.loads(capsys.readouterr().out)
    assert j["baseline_stale"] is True and j["change_pct"] is None


def test_rebaseline_reprices_the_same_window_and_keeps_a_backup(profiles, tmp_path, monkeypatch, capsys):
    report, path = _saved_baseline(profiles, tmp_path, monkeypatch)
    old = json.loads(path.read_text())
    old.pop("prices")
    old["per_day"] = 99999.0  # priced with other prices
    path.write_text(json.dumps(old))
    monkeypatch.setattr(spend.time, "time", lambda: NOW + 30 * DAY)  # the window must not follow "now"
    assert cli.main(["usage", "--rebaseline"]) in (0, None)
    new = json.loads(path.read_text())
    assert new["prices"] == "5.5" and (new["first"], new["last"]) == (report["first"], report["last"])
    assert new["per_day"] == pytest.approx(report["per_day"])
    backups = list(path.parent.glob("baseline.json.bak-*"))
    assert len(backups) == 1 and json.loads(backups[0].read_text())["per_day"] == 99999.0
    assert "re-priced" in capsys.readouterr().out


def test_rebaseline_without_a_baseline_or_window_exits_clearly(tmp_path, monkeypatch):
    monkeypatch.setenv("HERDR_KIT_USAGE_DIR", str(tmp_path / "usage"))
    monkeypatch.setattr(cli, "load", lambda **kw: NO_CONFIG)
    monkeypatch.setattr(spend, "config_dirs", lambda cfg: [])
    with pytest.raises(SystemExit, match="no baseline"):
        cli.main(["usage", "--rebaseline"])
    (tmp_path / "usage").mkdir()
    (tmp_path / "usage" / "baseline.json").write_text(json.dumps({"per_day": 1.0, "first": None}))
    with pytest.raises(SystemExit, match="first/last"):
        cli.main(["usage", "--rebaseline"])


def test_rebaseline_with_an_empty_rescan_leaves_the_baseline_alone(profiles, tmp_path, monkeypatch):
    _, path = _saved_baseline(profiles, tmp_path, monkeypatch)
    before = path.read_bytes()
    monkeypatch.setattr(spend, "config_dirs", lambda cfg: [str(tmp_path / "nothing")])
    with pytest.raises(SystemExit, match="no calls in the baseline window"):
        cli.main(["usage", "--rebaseline"])
    assert path.read_bytes() == before and not list(path.parent.glob("baseline.json.bak-*"))


def test_rebaseline_without_per_day_in_the_old_file_still_works(profiles, tmp_path, monkeypatch, capsys):
    _, path = _saved_baseline(profiles, tmp_path, monkeypatch)
    old = json.loads(path.read_text())
    del old["per_day"]
    path.write_text(json.dumps(old))
    assert cli.main(["usage", "--rebaseline"]) in (0, None)
    assert "? ->" in capsys.readouterr().out


@pytest.mark.parametrize("extra", [["--save-baseline"], ["--days", "3"]])
def test_rebaseline_refuses_other_options(extra, monkeypatch):
    monkeypatch.setattr(cli, "load", lambda **kw: NO_CONFIG)
    with pytest.raises(SystemExit, match="use it alone"):
        cli.main(["usage", "--rebaseline", *extra])


# --- hk usage --messages: woken turns per sender and project --------------------------------------------

MSG = ('Another Claude session sent a message:\n<cross-session-message from="uds:/tmp/s.sock" '
       'from-name="{n}" from-mode="bypass">\n{body}\n</cross-session-message>')


def _mid_turn(t):
    return {"type": "user", "timestamp": iso(t), "message": {"role": "user", "content": [
        {"type": "tool_result", "content": "Another Claude session sent a message while you were working"}]}}


def test_messages_groups_woken_turns_by_sender_and_project(tmp_path):
    p = tmp_path / ".claude" / "projects" / "-home-user-projects-app" / "s1.jsonl"
    transcript(p, user(MSG.format(n="api-main", body="status"), NOW - 100),
               call("m1", NOW - 99, out=1000), call("m2", NOW - 98, out=1000),
               user("a prompt", NOW - 50), call("m3", NOW - 49, out=1000),
               user(MSG.format(n="HQ", body="do X"), NOW - 40), call("m4", NOW - 39, out=1000))
    calls = spend.scan([tmp_path / ".claude"], since=NOW - DAY, until=NOW)
    r = spend.messages(calls, 1)
    flows = {(f["sender"], f["project"]): f for f in r["flows"]}
    assert flows[("api-main", "app")]["turns"] == 1 and flows[("api-main", "app")]["calls_per_turn"] == 2
    assert flows[("HQ", "app")]["turns"] == 1
    assert r["turns"] == 2 and r["short_turns"]["count"] == 2
    assert pytest.approx(r["total"]) == sum(f["cost"] for f in r["flows"])
    assert pytest.approx(r["total"]) == 3 * 0.02                     # m3 follows a prompt: not a woken turn
    assert pytest.approx(sum(f["share"] for f in r["flows"])) == 100


def test_messages_without_from_name_count_under_question_mark(tmp_path):
    p = tmp_path / ".claude" / "projects" / "-home-user-projects-app" / "s1.jsonl"
    transcript(p, user('Another Claude session sent a message:\n<cross-session-message from="uds:/tmp/s.sock">x'
                       '</cross-session-message>', NOW - 100), call("m1", NOW - 99, out=1000))
    r = spend.messages(spend.scan([tmp_path / ".claude"], since=NOW - DAY, until=NOW), 1)
    assert [(f["sender"], f["turns"]) for f in r["flows"]] == [("?", 1)]


def test_messages_mid_turn_message_does_not_open_a_turn(tmp_path):
    p = tmp_path / ".claude" / "projects" / "-home-user-projects-app" / "s1.jsonl"
    transcript(p, user(MSG.format(n="A", body="x"), NOW - 100), call("m1", NOW - 99, out=1000),
               _mid_turn(NOW - 98), call("m2", NOW - 97, out=1000))
    calls = spend.scan([tmp_path / ".claude"], since=NOW - DAY, until=NOW)
    r = spend.messages(calls, 1)
    assert [(f["sender"], f["turns"], f["calls_per_turn"]) for f in r["flows"]] == [("A", 1, 2)]
    assert calls.messages["arrived mid-turn"] == 1


def test_messages_turn_across_window_edge_counts_inside_calls_once(tmp_path):
    p = tmp_path / ".claude" / "projects" / "-home-user-projects-app" / "s1.jsonl"
    transcript(p, user(MSG.format(n="B", body="y"), NOW - DAY - 30), call("m0", NOW - DAY - 25, out=1000),
               user(MSG.format(n="A", body="x"), NOW - DAY - 10), call("m1", NOW - DAY - 5, out=1000),
               call("m2", NOW - DAY + 5, out=1000))
    r = spend.messages(spend.scan([tmp_path / ".claude"], since=NOW - DAY, until=NOW), 1)
    assert r["turns"] == 1                                           # B's turn has no call in the window
    assert [(f["sender"], f["turns"], f["calls_per_turn"]) for f in r["flows"]] == [("A", 1, 1)]


def test_cli_messages_text_and_json(profiles, monkeypatch, capsys):
    monkeypatch.setattr(spend, "config_dirs", lambda cfg: profiles)
    monkeypatch.setattr(spend.time, "time", lambda: NOW)
    monkeypatch.setattr(cli, "load", lambda **kw: NO_CONFIG)
    assert cli.main(["usage", "--messages", "--json"]) in (0, None)
    data = json.loads(capsys.readouterr().out)
    assert {"turns", "total", "per_day", "short_turns", "flows"} <= set(data)
    assert data["turns"] == 1 and data["flows"][0]["sender"] == "?" and data["flows"][0]["project"] == "acme"
    cli.main(["usage", "--messages"])
    out = capsys.readouterr().out
    assert out.startswith("last 7 days: ") and "woken turns" in out and "subagents not included" in out
    assert f"{data['turns']} woken turns" in out and f"${data['total']:.2f}" in out   # same numbers as the JSON
    assert "? → acme" in out


@pytest.mark.parametrize("extra", [["--save-baseline"], ["--rebaseline"], ["--breakdown"]])
def test_messages_refuses_baseline_and_breakdown(extra):
    with pytest.raises(SystemExit) as e:
        cli.main(["usage", "--messages", *extra])
    assert "--messages" in str(e.value)


def test_breakdown_mid_turn_count_is_unchanged_by_turn_records(tmp_path):
    """A prompt that quotes a message still counts as "arrived mid-turn", as before `--messages`."""
    p = tmp_path / ".claude" / "projects" / "-home-user-projects-app" / "s1.jsonl"
    transcript(p, user("look at this: Another Claude session sent a message: x", NOW - 100),
               call("m1", NOW - 99, out=1000))
    calls = spend.scan([tmp_path / ".claude"], since=NOW - DAY, until=NOW)
    assert calls.messages == {"woke a turn": 0, "arrived mid-turn": 1}
    assert spend.messages(calls, 1)["turns"] == 0


def test_messages_days_must_be_at_least_one():
    with pytest.raises(SystemExit) as e:
        cli.main(["usage", "--messages", "--days", "0"])
    assert "--messages" in str(e.value)


def test_cli_messages_flow_rows_match_the_json(profiles, monkeypatch, capsys):
    monkeypatch.setattr(spend, "config_dirs", lambda cfg: profiles)
    monkeypatch.setattr(spend.time, "time", lambda: NOW)
    monkeypatch.setattr(cli, "load", lambda **kw: NO_CONFIG)
    cli.main(["usage", "--messages", "--days", "3", "--json"])
    data = json.loads(capsys.readouterr().out)
    assert data["days"] == 3
    cli.main(["usage", "--messages", "--days", "3"])
    out = capsys.readouterr().out
    assert out.startswith("last 3 days: ")
    for f in data["flows"]:
        assert (f"{f['sender']} → {f['project']}  {f['turns']} turns  ${f['cost']:.2f}  ${f['per_turn']:.3f}/turn  "
                f"{f['calls_per_turn']:.1f} calls/turn  {f['share']:.1f}%") in out
