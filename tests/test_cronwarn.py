# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk crons hook`: a SessionStart hook that tells an agent its state file lists session crons to re-create."""
import io
import json

import pytest

from herdr_kit import config, cronwarn

STATE = """# HQ stan

## Zadania w tle
- Cron 0e802cec — PRZEPŁYW `7,37 * * * *` (WIP, agenty idle, CI).
- Cron 904ca74e — PR-merge co 2 h o :17 (6 repo).
- Podagenty: brak. Monitory/powłoki: brak.

## Ticki
- Cron 11111111 — to nie jest sekcja zadań w tle
"""


def test_rows_are_the_crons_of_the_background_section_without_their_ids():
    assert cronwarn.rows(STATE) == ["PRZEPŁYW `7,37 * * * *` (WIP, agenty idle, CI).", "PR-merge co 2 h o :17 (6 repo)."]


@pytest.mark.parametrize("text", ["", "no section here\n- Cron a1 — x\n", "## Zadania w tle\n- Podagenty: brak.\n",
                                  "## Zadania w tle\n- Cron brak\n"])
def test_no_crons_means_no_rows(text):
    assert cronwarn.rows(text) == []


def test_the_english_heading_and_dash_variants_work():
    text = "## Background tasks\n* Cron ab12 - nightly check `0 3 * * *`\n- cron cd34 – another\n## Next\n"
    assert cronwarn.rows(text) == ["nightly check `0 3 * * *`", "another"]


def test_the_warning_names_the_crons_and_the_file_in_the_ui_language():
    pl = cronwarn.message(["a", "b"], "/x/hq.md", "pl")
    en = cronwarn.message(["a", "b"], "/x/hq.md", "en")
    for text in (pl, en):
        assert "/x/hq.md" in text and "- a" in text and "- b" in text and "CronCreate" in text and "CronList" in text
    assert pl != en


def test_the_warning_says_check_first_and_never_claims_that_no_cron_runs():
    pl = cronwarn.message(["a"], "/x/hq.md", "pl")
    en = cronwarn.message(["a"], "/x/hq.md", "en")
    assert en.index("CronList") < en.index("CronCreate") and pl.index("CronList") < pl.index("CronCreate")
    assert "none of yours is running" not in en and "żaden z Twoich" not in pl


@pytest.fixture
def hq(home, write_config, tmp_path):
    state = tmp_path / "hq.md"
    state.write_text(STATE)
    write_config(f'''
[[project]]
name = "x"
path = "{home}"
[[compact.rule]]
agents = ["hq"]
state_file = "{state}"
''')
    return config.load(check_paths=False), state


def run_hook(cfg, event=None, here=("sess-c", "hq"), capsys=None):
    rc = cronwarn.hook(io.StringIO(json.dumps(event or {"source": "compact"})), cfg=cfg, whoami=lambda: here)
    return rc, capsys.readouterr().out if capsys else ""


def test_the_hook_emits_the_warning_as_session_start_context(hq, capsys):
    cfg, state = hq
    rc, out = run_hook(cfg, capsys=capsys)
    ctx = json.loads(out)["hookSpecificOutput"]
    assert rc == 0 and ctx["hookEventName"] == "SessionStart"
    assert "PRZEPŁYW" in ctx["additionalContext"] and str(state) in ctx["additionalContext"]


def test_the_hook_asks_for_the_file_of_the_agent_whatever_the_session(hq, capsys):
    cfg, _ = hq
    for session in ("sess-a", "sess-d"):
        _, out = run_hook(cfg, here=(session, "hq"), capsys=capsys)
        assert "PRZEPŁYW" in out


@pytest.mark.parametrize("text", ["", "## Zadania w tle\n- Podagenty: brak.\n"])
def test_a_state_file_without_crons_says_nothing(hq, capsys, text):
    cfg, state = hq
    state.write_text(text)
    assert run_hook(cfg, capsys=capsys) == (0, "")


def test_no_state_file_outside_herdr_or_garbage_input_says_nothing_and_never_fails(hq, capsys, tmp_path):
    cfg, state = hq
    state.unlink()
    assert run_hook(cfg, capsys=capsys) == (0, "")
    state.write_text(STATE)
    assert run_hook(cfg, here=None, capsys=capsys) == (0, "")
    assert cronwarn.hook(io.StringIO("not json"), cfg=cfg, whoami=lambda: ("sess-c", "hq")) == 0
    assert cronwarn.hook(io.StringIO("{}"), cfg=cfg, whoami=lambda: 1 / 0) == 0


def test_the_cli_hook_is_wired(hq, monkeypatch, capsys):
    from herdr_kit import cli
    cfg, _ = hq
    monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
    monkeypatch.setattr(cronwarn.inbox, "whoami", lambda *a, **k: ("sess-c", "hq"))
    cli.main(["crons", "hook"])
    assert "PRZEPŁYW" in capsys.readouterr().out


def test_doctor_warns_for_a_profile_without_the_hook_only_when_crons_are_listed(home, write_config, tmp_path, monkeypatch):
    prof = tmp_path / "profile"
    prof.mkdir()
    write_config(f'''
[[project]]
name = "x"
path = "{home}"
[[session]]
name = "sess-a"
env = {{ CLAUDE_CONFIG_DIR = "{prof}" }}
''')
    cfg = config.load(check_paths=False)
    states = tmp_path / "state"
    states.mkdir()
    monkeypatch.setattr(cronwarn.compact, "DEFAULT_STATE", str(states / "{agent}.md"))
    seen = []
    cronwarn.doctor_check(cfg, lambda *a, **k: seen.append(a))
    assert seen == []                                           # no agent lists crons: no nag
    (states / "hq.md").write_text(STATE)
    cronwarn.doctor_check(cfg, lambda *a, **k: seen.append(a))
    assert len(seen) == 1 and str(prof) in seen[0][1] and "hq" in seen[0][1]
    (prof / "settings.json").write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [
        {"type": "command", "command": cronwarn.HOOK_COMMAND}]}]}}))
    seen.clear()
    cronwarn.doctor_check(cfg, lambda *a, **k: seen.append(a))
    assert seen == []
