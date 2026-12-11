# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT
"""A prompt must never land in text the operator is typing. The screens are the ANSI forms Claude Code 2.1.332 draws,
as `herdr agent read --format ansi` gives them."""
import pytest

from herdr_kit import herdr, inputbox

GREY = "\x1b[0m\x1b[38;2;136;136;136m"
END = "\x1b[0m"
RULE = GREY + "─" * 60 + END
PINK = "\x1b[0m\x1b[38;2;253;93;177m"


def screen(*box, above="● done", below="  ⏵⏵ bypass permissions on (shift+tab to cycle)"):
    return "\r\n".join([above, "", GREY + "─" * 50 + " Herdr ─" + END, *box, RULE, below])


EMPTY = screen("❯\xa0" + END)
PLACEHOLDER = screen("❯\xa0" + END + "\x1b[2mTry \"fix lint errors\"" + END)
DRAFT = screen("❯\xa0half a sente")


@pytest.mark.parametrize("name, text, expected", [
    ("empty box", EMPTY, "empty"),
    ("dim placeholder", PLACEHOLDER, "empty"),
    ("cursor drawn inverse on the placeholder", screen("❯\xa0\x1b[7mT" + END + "\x1b[2mry it" + END), "empty"),
    ("inverse space cursor alone", screen("❯\xa0\x1b[7m " + END), "empty"),
    ("typed text", DRAFT, "draft"),
    ("two lines", screen("❯\xa0first", "  second"), "draft"),
    ("only the second line has text", screen("❯\xa0", "  second"), "draft"),
    ("pasted block", screen("❯\xa0[Pasted text #1 +29 lines]"), "draft"),
    ("coloured command", screen("❯\xa0\x1b[38;2;177;185;249m/loop" + END + "\x1b[2m [interval]" + END), "draft"),
    ("text with a truecolor that has a 2 in it", screen("❯\xa0\x1b[38;2;2;2;2mx" + END), "draft"),
    ("bash mode, nothing typed yet", screen(PINK + "!\xa0" + END + "\x1b[2mTry it" + END), "draft"),
    ("bash mode command", screen(PINK + "!\xa0" + END + "ls"), "draft"),
    ("dialog instead of the box", "\r\n".join([RULE, "  Rewind", "", "  Esc to cancel"]), "menu"),
    ("trust dialog", " ❯ No, exit\r\n   Yes\r\n Enter to confirm · Esc to cancel", "menu"),
    ("a shell, no box", "➜  cwd claude", "unknown"),
    ("nothing", "", "unknown"),
    ("another layout", "> type your message", "unknown"),
])
def test_state_of_the_input_box(name, text, expected):
    assert inputbox.state(text) == expected, name


def test_the_box_is_the_last_one_on_the_screen_not_a_quoted_one_above():
    quoted = "\r\n".join([RULE, "❯\xa0old draft in a pasted log", RULE, "● answer"])
    assert inputbox.state(quoted + "\r\n" + EMPTY) == "empty"


def agents(fake_herdr, text):
    fake_herdr.set({"sessions": {"s1": {"running": True, "workspaces": [], "agents": [
        {"name": "bob", "pane_id": "w1:p1", "agent": "claude", "agent_status": "idle", "screen": text}]}}})


def prompts(fake_herdr):
    return [c["args"] for c in fake_herdr.calls() if c["args"][:2] == ["agent", "prompt"]]


def test_prompt_types_into_an_empty_box(fake_herdr):
    agents(fake_herdr, PLACEHOLDER)
    herdr.prompt("s1", "bob", "hello")
    assert prompts(fake_herdr) == [["agent", "prompt", "bob", "hello"]]


@pytest.mark.parametrize("text", [DRAFT, "\r\n".join([RULE, "  Rewind", "  Esc to cancel"])])
def test_prompt_types_nothing_over_the_operator(fake_herdr, text):
    agents(fake_herdr, text)
    with pytest.raises(herdr.InputHeld, match="bob"):
        herdr.prompt("s1", "bob", "hello")
    assert prompts(fake_herdr) == []


def test_input_held_is_a_herdr_error_so_every_existing_handler_catches_it():
    assert issubclass(herdr.InputHeld, herdr.HerdrError)


def test_prompt_reads_the_bottom_of_the_pane_with_its_colours(fake_herdr):
    agents(fake_herdr, EMPTY)
    herdr.prompt("s1", "bob", "hello")
    read = next(c["args"] for c in fake_herdr.calls() if c["args"][:2] == ["agent", "read"])
    assert read == ["agent", "read", "bob", "--source", "recent", "--lines", "200", "--format", "ansi"]


def test_no_module_types_a_prompt_around_the_guard():
    """Every prompt of herdr-kit goes through herdr.prompt."""
    from pathlib import Path
    src = Path(herdr.__file__).parent
    raw = [f"{p.name}" for p in src.rglob("*.py") if p.name != "herdr.py"
           and '"agent", "prompt"' in p.read_text()]
    assert raw == []


def wake(body="verdict"):
    from herdr_kit import inbox
    return inbox.send("s1/bob", body, sender="herdr-kit", wake=True, system=True)


def test_a_wake_over_a_draft_keeps_the_message_for_later(fake_herdr):
    from herdr_kit import inbox
    agents(fake_herdr, DRAFT)
    msg, err = wake()
    assert err is None and msg["held"] is True
    assert prompts(fake_herdr) == []
    assert [m["body"] for _, m in inbox.pending("s1", "bob")] == ["verdict"]      # the prompt hook still delivers it
    assert [m["body"] for _, m in inbox.held("s1", "bob")] == ["verdict"]


def test_only_a_held_wake_counts_as_held(fake_herdr):
    from herdr_kit import inbox
    agents(fake_herdr, DRAFT)
    inbox.send("s1/bob", "status", sender="herdr-kit", system=True)
    assert inbox.held("s1", "bob") == []


def test_a_held_mark_goes_once_its_message_was_read(fake_herdr):
    from herdr_kit import inbox
    agents(fake_herdr, DRAFT)
    wake()
    d = inbox.box("s1", "bob")
    inbox.take("s1", "bob")
    assert inbox.held("s1", "bob") == []
    assert list(d.glob("*.held")) == []


def test_a_nudge_over_a_draft_puts_the_messages_back_and_says_so(fake_herdr):
    from herdr_kit import inbox
    agents(fake_herdr, DRAFT)
    wake()
    with pytest.raises(herdr.InputHeld):
        inbox.nudge("s1", "bob", inbox.held("s1", "bob"))
    assert [m["body"] for _, m in inbox.held("s1", "bob")] == ["verdict"]


def test_the_command_line_says_the_wake_was_held_and_succeeds(fake_herdr, capsys):
    from herdr_kit import cli
    agents(fake_herdr, DRAFT)
    cli.main(["inbox", "send", "s1/bob", "--wake", "--from", "operator", "verdict"])
    out = capsys.readouterr().out
    assert "not woken" in out and "unsent text" in out and "s1/bob" in out


def reads(fake_herdr):
    return [c["args"] for c in fake_herdr.calls() if c["args"][:2] == ["agent", "read"]]


def test_input_guard_off_types_over_a_draft(fake_herdr, write_config):
    write_config("[features]\ninput_guard = false\n")
    agents(fake_herdr, DRAFT)
    herdr.prompt("s1", "bob", "hello")
    assert prompts(fake_herdr) == [["agent", "prompt", "bob", "hello"]]
    assert reads(fake_herdr) == []


def test_input_guard_key_defaults_on_and_rejects_a_non_bool(home, write_config):
    from herdr_kit import config
    assert config.FEATURE_DEFAULTS["input_guard"] is True
    write_config('[features]\ninput_guard = "yes"\n')
    with pytest.raises(config.ConfigError) as e:
        config.load()
    assert "features.input_guard = 'yes': use true or false" in str(e.value)
    write_config("[features]\ninput_guard = false\n")                   # control: a bool loads
    assert config.load().feature("input_guard") is False


def test_guard_input_raises_before_anything_is_typed(fake_herdr):
    agents(fake_herdr, DRAFT)
    with pytest.raises(herdr.InputHeld, match="bob"):
        herdr.guard_input("s1", "bob")
    assert prompts(fake_herdr) == []
    agents(fake_herdr, EMPTY)
    assert herdr.guard_input("s1", "bob") is None                      # control: an empty box passes


def test_a_guarded_prompt_does_not_read_the_screen_again(fake_herdr):
    agents(fake_herdr, EMPTY)
    herdr.guard_input("s1", "bob")
    herdr.prompt("s1", "bob", "hello", guarded=True)
    assert len(reads(fake_herdr)) == 1
    assert prompts(fake_herdr) == [["agent", "prompt", "bob", "hello"]]


def test_guard_input_is_on_when_the_config_does_not_load(fake_herdr, write_config):
    write_config("[features\n")
    agents(fake_herdr, DRAFT)
    with pytest.raises(herdr.InputHeld):
        herdr.guard_input("s1", "bob")
