# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Carry items of the 0.66.2 pre-publication fixes."""
import json
import shlex

import pytest
from test_providers0660_carry import echoing_herdr, failing_herdr  # noqa: F401

from herdr_kit import config, herdr

KINDS = "use a list of claude, codex, gemini"


@pytest.mark.parametrize("v", [5, True, "codex", {}])
def test_a_non_list_providers_is_an_error_text_not_a_type_error(v):
    errors = []
    config.load_compact({"compact": {"providers": v}}, errors)
    assert errors == [f"[compact].providers = {v!r}: {KINDS}"]


def test_config_load_names_the_key(write_config):
    write_config("[compact]\nproviders = 5\n")
    with pytest.raises(config.ConfigError) as e:
        config.load(check_paths=False)
    assert f"[compact].providers = 5: {KINDS}" in e.value.errors
    assert not any("wrong type" in x for x in e.value.errors)


def test_a_rule_providers_that_is_not_a_list_is_named():
    errors = []
    config.load_compact({"compact": {"rule": [{"providers": 5}]}}, errors)
    assert errors == [f"compact.rule[0].providers = 5: {KINDS}"]


def test_a_valid_list_still_loads():
    errors = []
    raw = {"compact": {"providers": ["claude", "codex"]}}
    first = config.load_compact(raw, errors)
    second = config.load_compact(raw, errors)
    assert errors == []
    assert first["providers"] == ["claude", "codex"]
    assert first["providers"] is not second["providers"]
    assert first["providers"] is not raw["compact"]["providers"]


def test_shown_hides_what_follows_the_double_dash_but_the_program():
    args = ("agent", "start", "kb", "--kind", "codex", "--pane", "w1:p1", "--timeout", "90000",
            "--", "codex", "--api-key=sk-abc", "-m", "m1")
    assert herdr.shown(args) == "agent start kb --kind codex --pane w1:p1 --timeout 90000 -- codex <3 hidden>"
    assert herdr.shown(("agent", "start", "kb", "--")) == "agent start kb --"
    assert herdr.shown(("agent", "start", "kb", "--", "codex")) == "agent start kb -- codex"
    assert herdr.shown(("agent", "start", "kb", "--kind", "codex")) == "agent start kb --kind codex"
    assert herdr.shown(("agent", "prompt", "kb", "text")) == "agent prompt kb text"


def test_a_failing_start_names_no_agent_arg(failing_herdr):  # noqa: F811
    with pytest.raises(herdr.HerdrError) as e:
        herdr.call("sandbox", "agent", "start", "kb", "--kind", "codex", "--", "codex", "--api-key=sk-abc", "-m", "m1")
    text = str(e.value)
    assert "sk-abc" not in text and "m1" not in text
    assert text.startswith("herdr agent start kb --kind codex -- codex <3 hidden> failed: refused")


@pytest.fixture
def saying_herdr(home, monkeypatch):
    """A `herdr` binary that exits 1 and prints what the test puts in SAYS, byte for byte."""
    script = home / "saying-herdr"
    script.write_text('#!/bin/sh\nprintf "%s\\n" "$SAYS" >&2\nexit 1\n')
    script.chmod(0o755)
    monkeypatch.setenv("HERDR_BIN_PATH", str(script))
    return lambda text: monkeypatch.setenv("SAYS", text)


def test_a_quoted_or_json_escaped_echo_of_an_env_value_is_hidden(saying_herdr):
    item = 'K=va"l ue-1234'
    saying_herdr(f'bad {json.dumps(item)} and {shlex.quote(item)}')
    with pytest.raises(herdr.HerdrError) as e:
        herdr.call("sandbox", "workspace", "create", "--env", item)
    said = str(e.value).split("failed: ")[1]
    assert said == 'bad "K=<hidden>" and K=<hidden>'


def test_a_bare_value_of_eight_characters_is_hidden_in_the_output(saying_herdr):
    saying_herdr("bad value " + "abcdefgh" + "12" + " and " + "abcdefgh" + " and " + "abcdefg")
    with pytest.raises(herdr.HerdrError) as e:
        herdr.call("sandbox", "workspace", "create", "--env", "TOKEN=" + "abcdefgh" + "12", "--env", "Y=" + "abcdefgh",
                   "--env", "X=abcdefg")
    assert str(e.value).endswith("failed: bad value <hidden> and <hidden> and abcdefg")      # 10 and 8 hidden, 7 not


def test_a_cli_that_echoes_argv_does_not_leak_the_agent_args(echoing_herdr):  # noqa: F811
    with pytest.raises(herdr.HerdrError) as e:
        herdr.call("sandbox", "agent", "start", "kb", "--", "codex", "--api-key=sk-abc", "-m", "m1", "--env=K=" + "abcdefgh12")
    text = str(e.value)
    assert "sk-abc" not in text and "abcdefgh12" not in text
    assert text == ("herdr agent start kb -- codex <4 hidden> failed: "
                    "error: unexpected argument in: agent start kb -- codex <hidden> -m m1 <hidden>")


def test_a_json_or_quoted_echo_of_an_agent_arg_is_hidden(saying_herdr):
    arg = '--prompt=it"s a secret'
    saying_herdr(f"bad {json.dumps(arg)} and {shlex.quote(arg)}")
    with pytest.raises(herdr.HerdrError) as e:
        herdr.call("sandbox", "agent", "start", "kb", "--", "codex", arg)
    assert str(e.value).split("failed: ")[1] == 'bad "<hidden>" and <hidden>'


def test_the_program_word_and_the_args_before_the_separator_are_not_hidden(saying_herdr):
    saying_herdr("bad codex kb --kind codex")
    with pytest.raises(herdr.HerdrError) as e:
        herdr.call("sandbox", "agent", "start", "kb", "--kind", "codex", "--", "codex", "--api-key=sk-abc")
    assert str(e.value).split("failed: ")[1] == "bad codex kb --kind codex"


def test_an_env_item_that_is_the_double_dash_does_not_start_the_launch_args():
    assert herdr.shown(("agent", "start", "--env", "--", "codex", "-m", "m1")) == "agent start --env <hidden> codex -m m1"
    assert herdr.shown(("agent", "start", "--", "codex", "--env=K=" + "abcdefgh12")) == "agent start -- codex <1 hidden>"
