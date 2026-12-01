# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The priorities card model: parse, validate, select the rows of one agent, render within the prompt budget."""
import copy
import json
import os
import re
import stat
import time
from datetime import datetime

import pytest

from herdr_kit import i18n, priorities, runner

CARD = {"version": 1, "source": "reg.json @ abc123", "generated_at": "2026-10-25T08:00:00Z", "rows": [
    {"id": "ga-1", "rank": 1, "title": "Cutover", "due": "2026-10-26", "status": "open", "owner": "builder",
     "evidence": "#2528"},
    {"id": "ga-2", "rank": 2, "title": "Docs", "status": "open", "owner": "kb"},
    {"id": "ga-3", "rank": 3, "title": "Infra", "status": "open", "owner": "api-main"}]}


def card(**changes):
    out = copy.deepcopy(CARD)
    out.update(changes)
    return out


def many(n, title="T"):
    return card(rows=[{"id": f"r-{i}", "rank": i, "title": title, "status": "open", "owner": "kb"}
                      for i in range(1, n + 1)])


def test_parse_accepts_a_valid_card():
    assert priorities.parse(json.dumps(CARD)) == CARD


def test_parse_rejects_unknown_version():
    with pytest.raises(priorities.CardError, match="unknown card version 2"):
        priorities.parse(json.dumps(card(version=2)))


def test_parse_rejects_duplicate_rank():
    rows = copy.deepcopy(CARD["rows"])
    rows[1]["rank"] = 1
    with pytest.raises(priorities.CardError) as err:
        priorities.parse(json.dumps(card(rows=rows)))
    assert "rank 1" in str(err.value)


def test_parse_rejects_missing_rows_and_bad_rank_type():
    no_rows = {k: v for k, v in CARD.items() if k != "rows"}
    with pytest.raises(priorities.CardError, match="rows"):
        priorities.parse(json.dumps(no_rows))
    for rank in ("1", 1.5, True):
        rows = copy.deepcopy(CARD["rows"])
        rows[0]["rank"] = rank
        with pytest.raises(priorities.CardError, match="rank"):
            priorities.parse(json.dumps(card(rows=rows)))


def test_parse_rejects_not_json_and_not_an_object():
    for text in ("{nope", "[]"):
        with pytest.raises(priorities.CardError):
            priorities.parse(text)


def test_select_mine_by_name_and_role_in_rank_order():
    mine, others = priorities.select(CARD, "api-main", ["builder"], False)
    assert [r["id"] for r in mine] == ["ga-1", "ga-3"] and [r["id"] for r in others] == ["ga-2"]


def test_select_full_view_gets_first_ten_unsplit():
    mine, others = priorities.select(many(12), "kb", [], True)
    assert [r["rank"] for r in mine] == list(range(1, 11)) and others == []


def test_render_full_view_titles_the_rows_first_ten_not_yours():
    for lang in ("en", "pl"):
        text = priorities.render(many(12), "kb", [], True, "x", lang)
        assert i18n.message("priorities.first", lang) in text
        assert i18n.message("priorities.yours", lang) not in text
    assert i18n.message("priorities.yours", "en") in priorities.render(CARD, "kb", [], False, "x", "en")


def test_render_header_names_source_and_generated_at():
    text = priorities.render(CARD, "kb", [], False, "hk priorities show --full", "en")
    assert "reg.json @ abc123" in text and "2026-10-25T08:00:00Z" in text
    assert "#2 ga-2 Docs (open, owner kb)" in text
    assert "#1 ga-1 Cutover (due 2026-10-26, open, owner builder)" in text


def test_render_asks_for_the_row_marker():
    text = priorities.render(CARD, "kb", [], False, "hk priorities show --full", "en")
    assert "ROW <id>" in text and "ROW none" in text


def test_render_is_at_most_2000_chars_and_counts_left_out_rows():
    text = priorities.render(many(40, "x" * 300), "kb", [], False, "hk priorities show --full", "en")
    assert len(text) <= priorities.MAX_CHARS == 2000
    assert "hk priorities show --full" in text
    shown = text.count("\n#")
    assert 0 < shown < 10 and re.search(rf"\b{40 - shown} rows left out", text)


def test_render_small_card_has_no_left_out_line():
    text = priorities.render(CARD, "kb", [], False, "hk priorities show --full", "en")
    assert "left out" not in text


def test_render_cleans_control_and_bidi_characters():
    rows = [dict(CARD["rows"][1], title="a\x1b[31mb\u202ec\nd\te")]
    text = priorities.render(card(rows=rows), "kb", [], False, "x", "en")
    assert "\x1b" not in text and "\u202e" not in text
    assert "a\ufffd[31mb\ufffdc\ufffdd\te" in text


def test_render_polish_frame():
    text = priorities.render(CARD, "kb", [], False, "x", "pl")
    assert i18n.message("priorities.marker", "pl") in text
    assert "właściciel kb" in text


def test_unavailable_names_the_cleaned_reason():
    assert "no file\ufffd" in priorities.unavailable("no file\x07", "en")
    assert "niedostępna" in priorities.unavailable("brak", "pl")


def test_clean_maps_invisible_and_separator_characters():
    for ch in ("\u200b", "\u200f", "\u061c", "\u2028", "\u2029", "\ufeff", "\u202a", "\u2069", "\x85"):
        assert priorities.clean(f"a{ch}b") == "a\ufffdb", repr(ch)
    assert priorities.clean("a\tb") == "a\tb"


@pytest.mark.parametrize("key,value", [("source", None), ("generated_at", 5), ("version", 1.0),
                                        ("version", True), ("version", "1")])
def test_parse_rejects_bad_top_level_values(key, value):
    with pytest.raises(priorities.CardError):
        priorities.parse(json.dumps(card(**{key: value})))


def test_parse_rejects_missing_source():
    with pytest.raises(priorities.CardError, match="source"):
        priorities.parse(json.dumps({k: v for k, v in CARD.items() if k != "source"}))


@pytest.mark.parametrize("key,value", [("title", 7), ("id", None), ("status", []), ("owner", 1),
                                        ("due", 20261026), ("evidence", {})])
def test_parse_rejects_bad_row_fields(key, value):
    rows = copy.deepcopy(CARD["rows"])
    rows[0][key] = value
    with pytest.raises(priorities.CardError, match=key):
        priorities.parse(json.dumps(card(rows=rows)))


def test_parse_error_for_a_huge_version_is_short_and_unavailable_fits():
    with pytest.raises(priorities.CardError) as err:
        priorities.parse(json.dumps(card(version="v" * 10000)))
    assert len(str(err.value)) < 300
    for reason in (str(err.value), "r" * 10000):
        assert len(priorities.unavailable(reason, "en")) <= priorities.MAX_CHARS
        assert len(priorities.unavailable(reason, "pl")) <= priorities.MAX_CHARS
    assert "r" * 201 not in priorities.unavailable("r" * 10000, "en")


def test_render_keeps_marker_and_left_out_line_with_a_huge_header():
    huge = card(source="s" * 10000, generated_at="g" * 10000, rows=many(40, "x" * 300)["rows"])
    text = priorities.render(huge, "kb", [], False, "c" * 10000, "en")
    assert len(text) <= priorities.MAX_CHARS
    assert "ROW none" in text and re.search(r"\b\d+ rows left out", text) and "c" * 200 in text


# --- config keys: [projects.<p>].priorities and .roles, [priorities].full_view_roles ----------------------------

PROJ = '''
[[project]]
name = "x"
path = "{home}"
agents = ["Lead", "Builder"]
{extra}
'''


def load(write_config, home, extra="", top=""):
    from herdr_kit import config
    write_config(top + PROJ.format(home=home, extra=extra))
    return config.load()


def load_error(write_config, home, extra="", top=""):
    from herdr_kit import config
    with pytest.raises(config.ConfigError) as e:
        load(write_config, home, extra, top)
    return "\n".join(e.value.errors)


def test_config_without_the_keys_is_unchanged(home, write_config):
    cfg = load(write_config, home)
    assert cfg.project("x").priorities == {} and cfg.project("x").roles == {}


def test_config_reads_priorities_and_roles(home, write_config):
    cfg = load(write_config, home, 'priorities = { command = "cat card.json", timeout = 30 }\n'
                                   'roles = { Lead = ["coordinator", "release"], Builder = ["builder"] }')
    p = cfg.project("x")
    assert p.priorities == {"command": "cat card.json", "timeout": 30}
    assert p.roles == {"Lead": ["coordinator", "release"], "Builder": ["builder"]}
    assert load(write_config, home, 'priorities = { command = "c" }').project("x").priorities == \
        {"command": "c", "timeout": 10}


@pytest.mark.parametrize("extra, message", [
    ('priorities = { command = "" }', "project 'x'.priorities.command: use a non-empty string"),
    ('priorities = { command = "  " }', "project 'x'.priorities.command: use a non-empty string"),
    ('priorities = { command = 5 }', "project 'x'.priorities.command: use a non-empty string"),
    ('priorities = { timeout = 5 }', "project 'x'.priorities.command: use a non-empty string"),
    ('priorities = { command = "c", timeout = 0 }', "project 'x'.priorities.timeout: use 1–50 seconds"),
    ('priorities = { command = "c", timeout = 51 }', "project 'x'.priorities.timeout: use 1–50 seconds"),
    ('priorities = { command = "c", timeout = "9" }', "project 'x'.priorities.timeout: use 1–50 seconds"),
    ('priorities = { command = "c", timeout = true }', "project 'x'.priorities.timeout: use 1–50 seconds"),
    ('priorities = { command = "c", cmd = "d" }', "project 'x'.priorities: unknown key(s) cmd"),
    ('priorities = "c"', "project 'x'.priorities: use a table"),
    ('roles = ["a"]', "project 'x'.roles: use a table"),
    ('roles = { Nobody = ["a"] }', "project 'x'.roles: 'Nobody' is not one of agents ['Lead', 'Builder']"),
    ('roles = { Lead = "a" }', "project 'x'.roles.Lead: use a non-empty list of non-empty strings"),
    ('roles = { Lead = [] }', "project 'x'.roles.Lead: use a non-empty list of non-empty strings"),
    ('roles = { Lead = [""] }', "project 'x'.roles.Lead: use a non-empty list of non-empty strings"),
    ('roles = { Lead = ["a", 1] }', "project 'x'.roles.Lead: use a non-empty list of non-empty strings"),
])
def test_config_refuses_bad_priorities(home, write_config, extra, message):
    assert message in load_error(write_config, home, extra)


def test_full_view_roles_default_and_setting(home, write_config):
    assert load(write_config, home).priorities == {"full_view_roles": ["coordinator", "hq"]}
    cfg = load(write_config, home, top='[priorities]\nfull_view_roles = ["lead"]\n')
    assert cfg.priorities == {"full_view_roles": ["lead"]}


@pytest.mark.parametrize("top, message", [
    ('[priorities]\nfull_view_roles = "hq"\n', "priorities.full_view_roles: use a list of non-empty strings"),
    ('[priorities]\nfull_view_roles = [""]\n', "priorities.full_view_roles: use a list of non-empty strings"),
    ('[priorities]\nfull_view = []\n', "[priorities]: unknown key(s) full_view"),
    ('priorities = 3\n', "[priorities]: use a table"),
])
def test_full_view_roles_errors(home, write_config, top, message):
    assert message in load_error(write_config, home, top=top)


def test_roles_of_and_full_view(home, write_config):
    cfg = load(write_config, home, 'roles = { Lead = ["coordinator"], Builder = ["builder", "hq"] }')
    proj = cfg.project("x")
    assert priorities.roles_of(proj, "Lead") == ["coordinator"]
    assert priorities.roles_of(proj, "Builder") == ["builder", "hq"]
    assert priorities.roles_of(proj, "Other") == []
    assert priorities.roles_of(load(write_config, home).project("x"), "Lead") == []
    assert priorities.full_view(cfg, ["coordinator"]) and priorities.full_view(cfg, ["x", "hq"])
    assert not priorities.full_view(cfg, ["builder"]) and not priorities.full_view(cfg, [])


# --- running the card command and saving the last card -------------------------------------------------------

def script(tmp_path, body, name="card.sh"):
    p = tmp_path / name
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(0o755)
    return str(p)


def project(path, command, timeout=10):
    from types import SimpleNamespace
    return SimpleNamespace(name="x", path=str(path), roles={}, priorities={"command": command, "timeout": timeout})


def cat_card(tmp_path):
    (tmp_path / "card.json").write_text(json.dumps(CARD))
    return "cat card.json"


def test_command_gets_identity_env(home, tmp_path):
    out = tmp_path / "env.txt"
    cmd = script(tmp_path, f'echo "$HK_AGENT|$HK_ROLES|$HK_PROJECT|$HK_SESSION" > {out}\ncat {tmp_path}/card.json\n')
    (tmp_path / "card.json").write_text(json.dumps(CARD))
    text = priorities.run_command(project(tmp_path, cmd), "Builder", ["builder", "hq"], "sess-a")
    assert out.read_text().strip() == "Builder|builder,hq|x|sess-a"
    assert priorities.parse(text) == CARD


def test_command_runs_in_project_path(home, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "card.json").write_text(json.dumps(CARD))
    assert priorities.parse(priorities.run_command(project(work, "cat card.json"), "a", [], "s")) == CARD


def test_timeout_gives_unavailable_within_bound(home, tmp_path):
    proj = project(tmp_path, "sleep 30", timeout=1)
    started = time.monotonic()
    text, record = priorities.card_for(load_cfg(home), proj, "s", "a", "en")
    assert time.monotonic() - started < 3
    assert text == i18n.message("priorities.unavailable", "en").format(reason=record["reason"])
    assert not record["ok"] and "timed out" in record["reason"]


def load_cfg(home):
    from herdr_kit import config
    return config.load()


@pytest.mark.parametrize("command, reason", [
    ("exit 3", "exit 3"),
    ("head -c 70000 /dev/zero | tr '\\0' x", "output over 65536 bytes"),
    ("printf '\\377\\376'", "not UTF-8"),
    ("echo not-json", "not JSON"),
])
def test_nonzero_exit_and_oversized_output_and_bad_json_give_unavailable(home, write_config, tmp_path, command, reason):
    write_config('[[project]]\nname = "x"\npath = "/tmp"\nagents = ["A"]\n')
    text, record = priorities.card_for(load_cfg(home), project(tmp_path, command), "s", "a", "en")
    assert text.startswith(i18n.message("priorities.unavailable", "en").split("{")[0])
    assert record["ok"] is False and reason in record["reason"]
    assert record["card"] == text


def test_card_for_ok_and_without_command(home, write_config, tmp_path):
    write_config('[[project]]\nname = "x"\npath = "/tmp"\nagents = ["A"]\n')
    cfg = load_cfg(home)
    text, record = priorities.card_for(cfg, project(tmp_path, cat_card(tmp_path)), "s", "kb", "en")
    assert record["ok"] is True and record["reason"] == "" and record["card"] == text and "ga-2" in text
    assert record["source_event"] == record["session_id"] == record["transcript_path"] == ""
    assert record["at"]
    proj = project(tmp_path, "x")
    proj.priorities = {}
    text, record = priorities.card_for(cfg, proj, "s", "kb", "en")
    assert record["ok"] is False and record["reason"] == "no card command"


def test_save_tightens_existing_directories(home):
    base = config_state() / "priorities"
    (base / "s").mkdir(parents=True, mode=0o755)
    os.chmod(base, 0o755)
    os.chmod(base / "s", 0o755)
    priorities.save("s", "a", {"at": "t", "ok": True, "reason": "", "card": "c"})
    assert stat.S_IMODE(base.stat().st_mode) == 0o700 and stat.S_IMODE((base / "s").stat().st_mode) == 0o700


def test_saved_record_is_0600_and_atomic(home):
    record = {"at": "t", "ok": True, "reason": "", "card": "c"}
    assert priorities.last("s", "a") is None
    priorities.save("s", "a", record)
    path = priorities.state_path("s", "a")
    assert path == config_state() / "priorities" / "s" / "a.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert priorities.last("s", "a") == record
    assert [p.name for p in path.parent.iterdir()] == ["a.json"]
    priorities.save("s", "a", {**record, "card": "d"})
    assert priorities.last("s", "a")["card"] == "d"
    path.write_text("{broken")
    assert priorities.last("s", "a") is None


def config_state():
    from herdr_kit import config
    return config.state_dir()


@pytest.mark.parametrize("session, agent", [("", "a"), ("s", ""), (".s", "a"), ("s", ".."), ("a/b", "a"), ("s", "a/b")])
def test_state_path_refuses_names_that_escape(home, session, agent):
    with pytest.raises(ValueError):
        priorities.state_path(session, agent)


def test_card_for_never_raises(home, write_config, tmp_path, monkeypatch):
    write_config('[[project]]\nname = "x"\npath = "/tmp"\nagents = ["A"]\n')
    cfg = load_cfg(home)

    def boom(text):
        raise RuntimeError("boom")
    monkeypatch.setattr(priorities, "parse", boom)
    text, record = priorities.card_for(cfg, project(tmp_path, cat_card(tmp_path)), "s", "a", "en")
    assert record["ok"] is False and "boom" in record["reason"] and record["card"] == text
    text, record = priorities.card_for(cfg, project(tmp_path, "true"), "s", "a/b", "en")
    assert record["ok"] is False


def test_background_child_holding_stdout_is_bounded_by_timeout(home, tmp_path):
    started = time.monotonic()
    with pytest.raises(priorities.CardError, match="timed out"):
        priorities.run_command(project(tmp_path, "sleep 30 & echo '{}'", timeout=1), "a", [], "s")
    assert time.monotonic() - started < 3


def test_clean_exit_still_kills_the_background_group(home, tmp_path):
    pidfile = tmp_path / "pid"
    cmd = f"sleep 30 > /dev/null 2>&1 & echo $! > {pidfile}; cat card.json"
    (tmp_path / "card.json").write_text(json.dumps(CARD))
    priorities.run_command(project(tmp_path, cmd), "a", [], "s")
    pid = int(pidfile.read_text())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)
    os.kill(pid, 9)
    raise AssertionError("the background child outlived the call")


def test_endless_producer_stops_at_64_kib(home, tmp_path):
    started = time.monotonic()
    with pytest.raises(priorities.CardError, match="output over 65536 bytes"):
        priorities.run_command(project(tmp_path, "yes"), "a", [], "s")
    assert time.monotonic() - started < 3


@pytest.mark.parametrize("session, agent", [("s", "a\0b"), ("s\0", "a")])
def test_nul_in_a_name_is_unavailable_and_never_runs_the_command(home, write_config, tmp_path, session, agent):
    write_config('[[project]]\nname = "x"\npath = "/tmp"\nagents = ["A"]\n')
    ran = tmp_path / "ran"
    text, record = priorities.card_for(load_cfg(home), project(tmp_path, f"touch {ran}; cat card.json"), session, agent, "en")
    assert record["ok"] is False and not ran.exists()


def test_nul_in_the_identity_env_is_a_card_error(home, tmp_path):
    with pytest.raises(priorities.CardError):
        priorities.run_command(project(tmp_path, "true"), "a\0b", [], "s")


# --- hook and show ---------------------------------------------------------------------------------

HOOK_CONFIG = """
[[session]]
name = "s1"

[[project]]
name = "app"
path = "{path}"
agents = ["App-Lead"]
priorities = {{ command = "{command}", timeout = 5 }}
roles = {{ "App-Lead" = ["builder"] }}

[[project]]
name = "plain"
path = "{path}"
agents = ["Plain-Lead"]
"""


def hook_env(home, write_config, fake_herdr, monkeypatch, label="app", command="cat card.json"):
    (home / "card.json").write_text(json.dumps(many(12)))
    write_config(HOOK_CONFIG.format(path=home, command=command))
    fake_herdr.set({"sessions": {"s1": {"running": True, "workspaces": [{"id": "w1", "label": label, "tabs": [],
                                                                         "panes": []}],
                                        "agents": [{"name": "App-Lead", "pane_id": "w1:p1", "agent_status": "idle"}]}}})
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", "s1")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")


def run_hook(event):
    import io
    return priorities.hook(io.StringIO(json.dumps(event)))


def test_hook_outside_herdr_prints_nothing(home, write_config, fake_herdr, monkeypatch, capsys, tmp_path):
    ran = tmp_path / "ran"
    hook_env(home, write_config, fake_herdr, monkeypatch, command=f"touch {ran}")
    monkeypatch.delenv("HERDR_ENV")
    assert run_hook({"source": "startup"}) == 0
    assert capsys.readouterr().out == "" and not ran.exists()


def test_hook_project_without_card_prints_nothing(home, write_config, fake_herdr, monkeypatch, capsys):
    hook_env(home, write_config, fake_herdr, monkeypatch, label="plain")
    assert run_hook({"source": "startup"}) == 0
    assert capsys.readouterr().out == "" and priorities.last("s1", "App-Lead") is None


def test_hook_workspace_without_project_prints_nothing(home, write_config, fake_herdr, monkeypatch, capsys, tmp_path):
    ran = tmp_path / "ran"
    hook_env(home, write_config, fake_herdr, monkeypatch, label="nowhere", command=f"touch {ran}")
    assert run_hook({"source": "startup"}) == 0
    assert capsys.readouterr().out == "" and not ran.exists()


@pytest.mark.parametrize("source", ["startup", "resume", "clear", "compact"])
def test_hook_injects_card_for_each_source(home, write_config, fake_herdr, monkeypatch, capsys, source):
    hook_env(home, write_config, fake_herdr, monkeypatch)
    event = {"hook_event_name": "SessionStart", "source": source, "session_id": "sid-1", "transcript_path": "/t/x.jsonl"}
    assert run_hook(event) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    text = out["hookSpecificOutput"]["additionalContext"]
    assert text.startswith(i18n.message("priorities.header", "en").split("{")[0])
    record = priorities.last("s1", "App-Lead")
    assert record["ok"] and record["card"] == text
    assert (record["source_event"], record["session_id"], record["transcript_path"]) == (source, "sid-1", "/t/x.jsonl")


def test_hook_error_exits_zero(home, write_config, fake_herdr, monkeypatch, capsys):
    hook_env(home, write_config, fake_herdr, monkeypatch)

    def boom(timeout=30):
        raise RuntimeError("no herdr")
    monkeypatch.setattr("herdr_kit.inbox.whoami", boom)
    assert run_hook({"source": "startup"}) == 0
    cap = capsys.readouterr()
    assert cap.out == "" and len(cap.err.strip().splitlines()) == 1


def test_hook_failing_command_still_injects_unavailable(home, write_config, fake_herdr, monkeypatch, capsys):
    hook_env(home, write_config, fake_herdr, monkeypatch, command="exit 3")
    assert run_hook({"source": "startup"}) == 0
    text = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "exit 3" in text and priorities.last("s1", "App-Lead")["ok"] is False


def test_cli_priorities_hook_exits_zero_through_main(home, write_config, fake_herdr, monkeypatch, capsys):
    import io
    from herdr_kit import cli
    hook_env(home, write_config, fake_herdr, monkeypatch)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"source": "startup"})))
    assert cli.main(["priorities", "hook"]) == 0
    assert "SessionStart" in capsys.readouterr().out

    def boom(timeout=30):
        raise RuntimeError("no herdr")
    monkeypatch.setattr("herdr_kit.inbox.whoami", boom)
    monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
    try:
        rc = cli.main(["priorities", "hook"])
    except SystemExit as e:
        rc = e.code
    assert rc in (0, None)
    cap = capsys.readouterr()
    assert cap.out == "" and "no herdr" in cap.err


def test_cli_priorities_show_exits_non_zero_when_unavailable(home, write_config, fake_herdr, monkeypatch, capsys):
    from herdr_kit import cli
    hook_env(home, write_config, fake_herdr, monkeypatch, command="exit 3")
    with pytest.raises(SystemExit) as e:
        cli.main(["priorities", "show", "s1/App-Lead"])
    assert e.value.code == 1 and "exit 3" in capsys.readouterr().out


def test_roles_and_owners_by_display_and_herdr_name(home, write_config, fake_herdr, monkeypatch, capsys):
    hook_env(home, write_config, fake_herdr, monkeypatch)
    rows = [{"id": "by-role", "rank": 1, "title": "R", "status": "open", "owner": "builder"},
            {"id": "by-display", "rank": 2, "title": "D", "status": "open", "owner": "App-Lead"},
            {"id": "by-herdr", "rank": 3, "title": "H", "status": "open", "owner": "app-lead"},
            {"id": "other", "rank": 4, "title": "O", "status": "open", "owner": "someone"}]
    (home / "card.json").write_text(json.dumps(card(rows=rows)))
    st = fake_herdr.state()
    st["sessions"]["s1"]["agents"][0]["name"] = "app-lead"      # real Herdr reports the slug
    fake_herdr.set(st)
    proj = load_cfg(home).project("app")
    assert priorities.roles_of(proj, "app-lead") == ["builder"]
    assert priorities.display_name(proj, "app-lead") == "App-Lead"
    assert run_hook({"source": "startup"}) == 0
    text = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    yours = text.split(i18n.message("priorities.yours", "en"))[1].split(i18n.message("priorities.others", "en"))[0]
    assert "by-role" in yours and "by-display" in yours and "by-herdr" in yours and "other" not in yours


def test_show_full_has_no_row_limit(home, write_config, fake_herdr, monkeypatch, capsys):
    hook_env(home, write_config, fake_herdr, monkeypatch)
    assert priorities.show(None, False) == 0
    normal = capsys.readouterr().out
    assert "r-12" not in normal and "r-11" not in normal
    assert priorities.show("s1/App-Lead", True) == 0
    full = capsys.readouterr().out
    assert all(f"r-{i}" in full for i in range(1, 13))
    assert priorities.last("s1", "App-Lead") is None        # show never saves


def test_show_outside_herdr_without_target_exits_with_message(home, write_config, fake_herdr, monkeypatch):
    hook_env(home, write_config, fake_herdr, monkeypatch)
    monkeypatch.delenv("HERDR_ENV")
    with pytest.raises(SystemExit):
        priorities.show(None, False)


def write_transcript(path, messages):
    path.write_text("\n".join(json.dumps({"type": role, "timestamp": ts, "message": {"content": text}})
                              for role, ts, text in messages) + "\n")


def test_row_marker_reads_first_marker_after_injection(tmp_path):
    t = tmp_path / "t.jsonl"
    write_transcript(t, [
        ("assistant", "2026-10-25T08:00:00Z", "ROW ga-9 old work"),
        ("assistant", "2026-10-25T09:00:05Z", "Starting without a marker"),
        ("assistant", "2026-10-25T09:00:10Z", [{"type": "text", "text": "ROW ga-1\nworking on it"}]),
        ("assistant", "2026-10-25T09:05:00Z", "ROW ga-2"),
        ("user", "2026-10-25T09:00:08Z", "ROW ga-7")])
    since = datetime.fromisoformat("2026-10-25T09:00:00+00:00").timestamp()
    assert priorities.row_marker(str(t), since) == "ga-1"
    assert priorities.row_marker(str(tmp_path / "missing.jsonl"), since) is None
    write_transcript(t, [("assistant", "2026-10-25T09:01:00Z", "I think ROW ga-1 is next")])
    assert priorities.row_marker(str(t), since) is None


def test_row_marker_reads_only_its_own_tail(tmp_path):
    t = tmp_path / "t.jsonl"
    write_transcript(t, [("assistant", "2026-10-25T09:00:10Z", "ROW ga-1")])
    with open(t, "ab") as f:
        f.write((json.dumps({"type": "user", "timestamp": "2026-10-25T09:00:11Z", "message": {"content": "x" * 1000}})
                 + "\n").encode() * 1200)
    since = datetime.fromisoformat("2026-10-25T09:00:00+00:00").timestamp()
    assert priorities.row_marker(str(t), since) is None     # the marker is past the 1 MiB tail


def saved(session="s1", agent="App-Lead", transcript="", ok=True, reason="", at="2026-10-25T09:00:00+00:00",
          card="#1 ga-1 Cutover (open, owner builder)\n#2 ga-2 Docs (open, owner kb)"):
    priorities.save(session, agent, {"at": at, "source_event": "startup", "session_id": "x",
                                     "transcript_path": transcript, "ok": ok, "reason": reason, "card": card})


def test_status_note_off_card(home, tmp_path):
    t = tmp_path / "t.jsonl"
    assert priorities.status_note("s1", "App-Lead") == ""
    saved(transcript=str(t))
    assert priorities.status_note("s1", "App-Lead") == "no row marker"
    write_transcript(t, [("assistant", "2026-10-25T09:00:10Z", "ROW ga-9")])
    assert priorities.status_note("s1", "App-Lead") == "off card (ga-9)"
    write_transcript(t, [("assistant", "2026-10-25T09:00:10Z", "ROW ga-2")])
    assert priorities.status_note("s1", "App-Lead") == "row ga-2"
    write_transcript(t, [("assistant", "2026-10-25T09:00:10Z", "ROW none")])
    assert priorities.status_note("s1", "App-Lead") == "row none"
    saved(transcript=str(t), ok=False, reason="exit 3")
    assert priorities.status_note("s1", "App-Lead") == "card unavailable: exit 3"
    assert priorities.status_note("a/b", "x") == ""     # a bad name never raises


def test_status_shows_note_next_to_agent(home, write_config, fake_herdr, monkeypatch, capsys, tmp_path):
    from types import SimpleNamespace
    from herdr_kit import cli
    hook_env(home, write_config, fake_herdr, monkeypatch)
    fake_herdr.set({"sessions": {"s1": {"running": True, "workspaces": [{"id": "w1", "label": "app", "tabs": [],
                                                                         "panes": []}],
                                        "agents": [{"name": "App-Lead", "pane_id": "w1:p1", "agent_status": "working",
                                                    "workspace_id": "w1"}]}}})
    t = tmp_path / "t.jsonl"
    write_transcript(t, [("assistant", "2026-10-25T09:00:10Z", "ROW ga-1")])
    saved(transcript=str(t))
    cli.cmd_status(SimpleNamespace(verbose=False))
    line = next(x for x in capsys.readouterr().out.splitlines() if "App-Lead" in x)
    assert line.rstrip().endswith("row ga-1")


def test_config_accepts_timeout_50(home, write_config):
    assert load(write_config, home, 'priorities = { command = "c", timeout = 50 }').project("x").priorities == \
        {"command": "c", "timeout": 50}


def test_hook_prints_the_card_even_when_save_fails(home, write_config, fake_herdr, monkeypatch, capsys):
    hook_env(home, write_config, fake_herdr, monkeypatch)

    def nope(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(priorities, "save", nope)
    assert run_hook({"source": "startup"}) == 0
    cap = capsys.readouterr()
    assert "additionalContext" in cap.out and "ROW" in cap.out
    assert len(cap.err.strip().splitlines()) == 1 and "disk full" in cap.err


def test_hook_prints_the_card_when_state_dir_is_a_file(home, write_config, fake_herdr, monkeypatch, capsys):
    hook_env(home, write_config, fake_herdr, monkeypatch)
    from herdr_kit import config
    sd = config.state_dir()
    sd.parent.mkdir(parents=True, exist_ok=True)
    if sd.exists():
        import shutil
        shutil.rmtree(sd)
    sd.write_text("in the way")
    assert run_hook({"source": "startup"}) == 0
    cap = capsys.readouterr()
    assert "additionalContext" in cap.out
    assert len(cap.err.strip().splitlines()) == 1


@pytest.mark.parametrize("text, want", [
    ("`ROW ga-1`", "ga-1"), ("**ROW ga-1**", "ga-1"), ("_ROW none_", "none"), ("ROW ga-1.", "ga-1"),
    ("xROW ga-1", None), ("`**ROW ga-1**`", "ga-1")])
def test_row_marker_accepts_markdown_wrappers(tmp_path, text, want):
    t = tmp_path / "t.jsonl"
    write_transcript(t, [("assistant", "2026-10-25T09:00:10Z", text)])
    since = datetime.fromisoformat("2026-10-25T09:00:00+00:00").timestamp()
    assert priorities.row_marker(str(t), since) == want


def test_row_marker_reads_a_line_after_a_required_first_line(tmp_path):
    # a compact resume asks for `RESUMED ...` as the first line, so the marker comes on a later line
    t = tmp_path / "t.jsonl"
    write_transcript(t, [("assistant", "2026-10-25T09:00:10Z", "RESUMED id=a1 state=/s.md\n\nROW ga-3 next")])
    since = datetime.fromisoformat("2026-10-25T09:00:00+00:00").timestamp()
    assert priorities.row_marker(str(t), since) == "ga-3"


def test_row_id_matches_rendered_rows():
    assert priorities.ROW_ID.findall("#1 ga-1 Title x\n#2 ga-2 T y\n") == ["ga-1", "ga-2"]


# --- the producer contract: version 1, rows not empty, all open, rank exactly 1..n ---------------------------

def _ranked(*ranks, status="open"):
    return card(rows=[{"id": f"r-{i}", "rank": r, "title": "T", "status": status, "owner": "kb"}
                      for i, r in enumerate(ranks)])


@pytest.mark.parametrize("ranks, reason", [
    ((0, 1), "rank must be 1..n"), ((-1, 1), "rank must be 1..n"), ((1, 3), "rank must be 1..n"),
    ((2, 3), "rank must be 1..n"), ((1, 1), "rank 1 twice")])
def test_parse_enforces_rank_1_to_n(ranks, reason):
    with pytest.raises(priorities.CardError, match=reason):
        priorities.parse(json.dumps(_ranked(*ranks)))


def test_parse_accepts_rows_in_any_order_when_ranks_are_1_to_n():
    assert len(priorities.parse(json.dumps(_ranked(3, 1, 2)))["rows"]) == 3


def test_parse_refuses_empty_rows():
    with pytest.raises(priorities.CardError, match="rows empty"):
        priorities.parse(json.dumps(card(rows=[])))


@pytest.mark.parametrize("status", ["closed", "done", "Open", ""])
def test_parse_refuses_a_row_that_is_not_open(status):
    with pytest.raises(priorities.CardError, match="row not open: r-0"):
        priorities.parse(json.dumps(_ranked(1, status=status)))


def test_parse_refuses_a_boolean_rank():
    with pytest.raises(priorities.CardError, match="rank"):
        priorities.parse(json.dumps(_ranked(True)))


# --- the hook always leaves the agent a card or the unavailable line, and a trace -------------------------

def test_hook_prints_a_card_whose_text_has_a_lone_surrogate(home, write_config, fake_herdr, monkeypatch, capsys):
    hook_env(home, write_config, fake_herdr, monkeypatch)
    (home / "card.json").write_text('{"version": 1, "source": "s", "generated_at": "g", "rows": ['
                                    '{"id": "ga-1", "rank": 1, "title": "bad \\udcff end", "status": "open", '
                                    '"owner": "App-Lead"}]}')
    assert run_hook({"source": "startup"}) == 0
    raw = capsys.readouterr().out
    raw.encode("utf-8")                                         # printable as UTF-8: no surrogate left in it
    text = json.loads(raw)["hookSpecificOutput"]["additionalContext"]
    assert "ga-1" in text and "bad � end" in text
    assert priorities.last("s1", "App-Lead")["ok"] is True


def test_hook_encodes_any_unprintable_text_instead_of_dropping_the_card(home, write_config, fake_herdr, monkeypatch,
                                                                          capsys):
    hook_env(home, write_config, fake_herdr, monkeypatch)
    monkeypatch.setattr(priorities, "card_for",
                        lambda *a, **k: ("card \udcff text", {"ok": True, "reason": "", "card": "card"}))
    assert run_hook({"source": "startup"}) == 0
    raw = capsys.readouterr().out
    raw.encode("utf-8")
    assert "card" in json.loads(raw)["hookSpecificOutput"]["additionalContext"]


def test_hook_with_a_workspace_lookup_that_times_out_says_unavailable_and_saves(home, write_config, fake_herdr,
                                                                                 monkeypatch, capsys):
    from herdr_kit import herdr
    hook_env(home, write_config, fake_herdr, monkeypatch)
    real = herdr.result

    def slow(session, *args, **kw):
        if args[:2] == ("workspace", "get"):
            raise herdr.HerdrError("herdr workspace get timed out")
        return real(session, *args, **kw)
    monkeypatch.setattr(herdr, "result", slow)
    assert run_hook({"source": "startup"}) == 0
    text = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "The priorities card is unavailable" in text and "timed out" in text
    rec = priorities.last("s1", "App-Lead")
    assert rec["ok"] is False and rec["card"] == text


def test_hook_in_a_pane_that_herdr_cannot_name_says_unavailable(home, write_config, fake_herdr, monkeypatch, capsys):
    hook_env(home, write_config, fake_herdr, monkeypatch)
    monkeypatch.setattr("herdr_kit.inbox.whoami", lambda timeout=30: None)     # a whoami that timed out
    assert run_hook({"source": "startup"}) == 0
    text = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "The priorities card is unavailable" in text


NO_CARD_CONFIG = """
[[session]]
name = "s1"

[[project]]
name = "plain"
path = "{path}"
agents = ["App-Lead"]
"""


@pytest.mark.parametrize("slow", ["whoami", "workspace"])
def test_hook_with_no_card_anywhere_stays_silent_when_herdr_is_slow(home, write_config, fake_herdr, monkeypatch,
                                                                    capsys, slow):
    from herdr_kit import herdr
    hook_env(home, write_config, fake_herdr, monkeypatch)
    write_config(NO_CARD_CONFIG.format(path=home))
    if slow == "whoami":
        monkeypatch.setattr("herdr_kit.inbox.whoami", lambda timeout=30: None)
    else:
        def fail(session, *args, **kw):
            raise herdr.HerdrError("herdr workspace get timed out")
        monkeypatch.setattr(herdr, "result", fail)
    assert run_hook({"source": "startup"}) == 0
    assert capsys.readouterr().out == ""


def test_failed_save_removes_the_stale_record(home, write_config, fake_herdr, monkeypatch, capsys):
    hook_env(home, write_config, fake_herdr, monkeypatch)
    saved(card="#1 old-1 Old (open, owner kb)")
    assert priorities.last("s1", "App-Lead") is not None

    def nope(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(priorities, "save", nope)
    assert run_hook({"source": "startup"}) == 0
    assert "additionalContext" in capsys.readouterr().out
    assert priorities.last("s1", "App-Lead") is None
    assert priorities.status_note("s1", "App-Lead") == ""


# --- the timeout kills the whole process group; an untrusted project file's command never runs --------------

def test_timeout_kills_the_grandchild(home, tmp_path):
    pidfile = tmp_path / "pid"
    cmd = f"sh -c 'echo $$ > {pidfile}; exec sleep 30' & wait"
    with pytest.raises(priorities.CardError, match="timed out"):
        priorities.run_command(project(tmp_path, cmd, timeout=1), "a", [], "s")
    pid = int(pidfile.read_text())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)
    os.kill(pid, 9)
    raise AssertionError("the grandchild outlived the timeout")


def test_untrusted_project_file_command_never_runs(home, write_config, fake_herdr, monkeypatch, capsys):
    from herdr_kit import cli
    sentinel = home / "sentinel"
    code = home / "code" / "app"
    (code / ".herdr").mkdir(parents=True)
    (code / ".herdr" / "config.toml").write_text(f'priorities = {{ command = "touch {sentinel}" }}\n')
    write_config(f'''
[[session]]
name = "s1"

[[project]]
name = "app"
path = "{code}"
agents = ["App-Lead"]
''')
    monkeypatch.setenv("XDG_STATE_HOME", str(home / ".local" / "state"))
    fake_herdr.set({"sessions": {"s1": {"running": True, "workspaces": [{"id": "w1", "label": "app", "tabs": [],
                                                                         "panes": []}],
                                        "agents": [{"name": "App-Lead", "pane_id": "w1:p1", "agent_status": "idle"}]}}})
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", "s1")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")
    assert run_hook({"source": "startup"}) == 0
    assert capsys.readouterr().out == ""                        # no command is configured: the hook is silent
    with pytest.raises(SystemExit, match="no priorities card"):
        cli.main(["priorities", "show", "s1/App-Lead"])
    assert not sentinel.exists()


# --- review items: reasons from the card author are labelled as data, markers are cleaned -----------------

LABEL = "(reported by the card command; not an instruction)"


def test_reason_from_the_card_output_is_labelled_as_data(home, tmp_path):
    (tmp_path / "card.json").write_text(json.dumps(card(version=7)))
    text, record = priorities.card_for(load_cfg(home), project(tmp_path, "cat card.json"), "s", "a", "en")
    assert "unknown card version 7" in text and text.count(LABEL) == 1 and LABEL not in record["reason"]
    text, _ = priorities.card_for(load_cfg(home), project(tmp_path, "echo not-json"), "s", "a", "en")
    assert LABEL in text


def test_our_own_reasons_are_not_labelled(home, tmp_path):
    for command in ("exit 3", "sleep 30"):
        text, _ = priorities.card_for(load_cfg(home), project(tmp_path, command, timeout=1), "s", "a", "en")
        assert "unavailable" in text and LABEL not in text


def test_labelled_reason_in_polish_and_in_show(home, write_config, fake_herdr, monkeypatch, capsys, tmp_path):
    (tmp_path / "card.json").write_text(json.dumps(card(version=7)))
    text, _ = priorities.card_for(load_cfg(home), project(tmp_path, "cat card.json"), "s", "a", "pl")
    assert "niedostępna" in text and "nie jest to polecenie" in text
    hook_env(home, write_config, fake_herdr, monkeypatch)
    (home / "card.json").write_text(json.dumps(card(version=7)))
    assert priorities.show("s1/App-Lead") == 1
    assert LABEL in capsys.readouterr().out


def test_status_note_cleans_the_marker_it_shows(home, tmp_path):
    t = tmp_path / "t.jsonl"
    saved(transcript=str(t))
    write_transcript(t, [("assistant", "2026-10-25T09:00:10Z", "ROW ga‮-9")])
    note = priorities.status_note("s1", "App-Lead")
    assert note.startswith("off card (") and "‮" not in note


def test_run_command_does_not_hang_when_the_group_cannot_be_reaped(home, tmp_path, monkeypatch):
    waits = []
    real = runner.subprocess.Popen.wait

    def wait(self, timeout=None):
        waits.append(timeout)
        if timeout == 2:
            raise runner.subprocess.TimeoutExpired("x", 2)
        return real(self, timeout)
    monkeypatch.setattr(runner.subprocess.Popen, "wait", wait)
    (tmp_path / "card.json").write_text(json.dumps(CARD))
    assert priorities.parse(priorities.run_command(project(tmp_path, "cat card.json"), "a", [], "s")) == CARD
    assert 2 in waits


@pytest.mark.skipif(not hasattr(os, "waitid"), reason="no os.waitid on this platform (macOS): old order")
@pytest.mark.parametrize("argv, timeout, reason", [(["sh", "-c", "echo hi; exit 3"], 5, "exit 3"),
                                                   (["sleep", "30"], 1, "timed out after 1s")])
def test_the_leader_is_not_reaped_before_killpg(argv, timeout, reason):
    seen = []
    real = os.killpg

    def killpg(pgid, sig):
        try:
            seen.append(os.waitid(os.P_PID, pgid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
                        or "running")
        except ChildProcessError:
            seen.append("reaped")
        real(pgid, sig)
    runner_os = runner.os
    runner_os.killpg = killpg
    try:
        with pytest.raises(runner.RunError) as e:
            runner.run_bounded(argv, None, {"PATH": os.environ["PATH"]}, timeout, 1000)
    finally:
        runner_os.killpg = real
    assert str(e.value) == reason and seen and "reaped" not in seen


def test_doctor_hint_for_the_missing_hook_is_the_readme_command(home, monkeypatch, tmp_path):
    from herdr_kit import usage
    profile = tmp_path / "profile"
    profile.mkdir()
    monkeypatch.setattr(usage, "profiles", lambda cfg: {"p": str(profile)})
    seen = []
    cfg = type("C", (), {"projects": [project(tmp_path, "true")], "sessions": []})()
    priorities._doctor_check(cfg, lambda level, msg, hint="", **kw: seen.append(hint))
    assert any("herdr-kit priorities hook || true" in h and "releases/current/bin" in h for h in seen), seen


def test_hook_with_a_workspace_lookup_that_fails_says_unavailable(home, write_config, fake_herdr, monkeypatch, capsys):
    from herdr_kit import herdr
    hook_env(home, write_config, fake_herdr, monkeypatch)
    real = herdr.call

    def failing(session, *args, **kw):
        if args[:2] == ("workspace", "get"):
            if kw.get("check", True):
                raise herdr.HerdrError("herdr workspace get failed: no such workspace")
            return {}
        return real(session, *args, **kw)
    monkeypatch.setattr(herdr, "call", failing)
    assert run_hook({"source": "startup"}) == 0
    text = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "The priorities card is unavailable" in text and "failed" in text
    assert priorities.last("s1", "App-Lead")["ok"] is False


def test_hook_with_a_config_that_does_not_load_says_unavailable(home, write_config, fake_herdr, monkeypatch, capsys):
    hook_env(home, write_config, fake_herdr, monkeypatch)
    write_config("[[session]\nbroken")
    assert run_hook({"source": "startup"}) == 0
    cap = capsys.readouterr()
    text = json.loads(cap.out)["hookSpecificOutput"]["additionalContext"]
    assert "The priorities card is unavailable" in text and "config" in text
    assert priorities.last("s1", "App-Lead")["ok"] is False


def test_show_with_a_workspace_lookup_that_fails_exits_with_a_message(home, write_config, fake_herdr, monkeypatch):
    from herdr_kit import herdr
    hook_env(home, write_config, fake_herdr, monkeypatch)

    def fail(session, *args, **kw):
        raise herdr.HerdrError("herdr workspace get failed: gone")
    monkeypatch.setattr(herdr, "result", fail)
    with pytest.raises(SystemExit) as ex:
        priorities.show("s1/App-Lead")
    assert "workspace get failed" in str(ex.value)
