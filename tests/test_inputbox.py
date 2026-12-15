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
    ("one character typed, cursor on it", screen("❯\xa0\x1b[7mx" + END), "draft"),
    ("one character typed, cursor after it", screen("❯\xa0x\x1b[7m " + END), "draft"),
    ("dialog instead of the box", "\r\n".join([RULE, "  Rewind", "", "  Esc to cancel"]), "menu"),
    ("trust dialog", " ❯ No, exit\r\n   Yes\r\n Enter to confirm · Esc to cancel", "menu"),
    ("dialog below an older empty box", EMPTY + "\r\n● next\r\n" + "\r\n".join(["  Rewind", "", "  Esc to cancel"]),
     "menu"),
    ("list with ❯ between rules", "\r\n".join([RULE, " ❯ 1. Yes", "   2. No", RULE, " Enter to confirm · Esc to cancel"]),
     "menu"),
    # Claude Code 2.1.341 writes the key hints of dialogs in lower case ("enter to confirm", "esc to close")
    ("lower-case footer, dialog instead of the box",
     "\r\n".join([RULE, "  Autocompact now defaults to 400k tokens", "", " ❯ Apply (all models)", "   Keep 1M", "",
                  "  enter to confirm · esc to close"]), "menu"),
    ("lower-case trust dialog", " ❯ No, exit\r\n   Yes\r\n enter to confirm · esc to cancel", "menu"),
    ("lower-case dialog below an older empty box",
     EMPTY + "\r\n● next\r\n" + "\r\n".join(["  Rewind", "", "  esc to cancel"]), "menu"),
    ("dialog closed with esc only", "\r\n".join([RULE, "  Some notice", "", "  esc to close"]), "menu"),
    ("single rule, no box", "\r\n".join(["● done", RULE, "  ⏵⏵ bypass"]), "unknown"),
    ("a shell, no box", "➜  cwd claude", "unknown"),
    ("nothing", "", "unknown"),
    ("another layout", "> type your message", "unknown"),
])
def test_state_of_the_input_box(name, text, expected):
    assert inputbox.state(text) == expected, name


def test_dialog_words_in_the_old_transcript_are_no_dialog():
    """A transcript that quotes a dialog's footer ("esc to cancel") more than DIALOG_LINES above the bottom does not turn
    the empty box under it into a menu."""
    filler = [f"● line {n}" for n in range(inputbox.DIALOG_LINES + 3)]
    for words in ("  Esc to cancel", "  esc to cancel", "  Enter to confirm · Esc to close", "  enter to confirm"):
        old = ["● the dialog said:", words, *filler]
        assert inputbox.state("\r\n".join([*old, EMPTY])) == "empty", words
        assert inputbox.state("\r\n".join([*old, DRAFT])) == "draft", words
        assert inputbox.state("\r\n".join([*old, "$ "])) == "unknown", words           # no box at all: not a menu either
        assert inputbox.state("\r\n".join(["● the dialog said:", words, "$ "])) == "menu", words    # control: close


def test_the_box_is_the_last_one_on_the_screen_not_a_quoted_one_above():
    quoted = "\r\n".join([RULE, "❯\xa0old draft in a pasted log", RULE, "● answer"])
    assert inputbox.state(quoted + "\r\n" + EMPTY) == "empty"


def test_a_quoted_draft_above_an_empty_box_is_not_the_box():
    quoted = "\r\n".join(["● run this:", RULE, "❯\xa0rm -rf build", RULE, "● answer"])
    assert inputbox.state(quoted + "\r\n" + EMPTY) == "empty"
    assert inputbox.state(quoted) == "draft"                            # control: alone it reads as a draft


def fake_call(monkeypatch, screens):
    """herdr.call that answers `agent read` from `screens` ({"200": text or an exception, ...} by `--lines`) and
    records the rest. Returns (the `--lines` values read, the prompts typed)."""
    read, typed = [], []

    def call(session, *args, **kw):
        if args[:2] == ("agent", "read"):
            n = args[args.index("--lines") + 1]
            read.append(n)
            if isinstance(screens[n], Exception):
                raise screens[n]
            return screens[n]
        typed.append(list(args))
        return ""
    monkeypatch.setattr(herdr, "call", call)
    return read, typed


def test_a_draft_taller_than_the_read_is_read_again_deeper(home, monkeypatch):
    full = screen("❯\xa0line 0", *[f"  line {i}" for i in range(1, 300)])
    tail = "\r\n".join(full.split("\r\n")[-200:])
    assert inputbox.state(tail) == "unknown" and inputbox.cut(tail)
    assert herdr.DEEP_LINES == 2000
    read, typed = fake_call(monkeypatch, {"200": tail, "2000": full})
    with pytest.raises(herdr.InputHeld, match="bob"):
        herdr.prompt("s1", "bob", "hello")
    assert read == ["200", "2000"] and typed == []


@pytest.mark.parametrize("text, expected", [
    ("\r\n".join(["  tail of a draft", RULE, "  ⏵⏵ bypass"]), True),
    ("\r\n".join(["", RULE, "  ⏵⏵ bypass"]), False),                  # nothing above the rule
    (EMPTY, False),                                                      # a whole box: two rules
    ("\r\n".join(["  tail", RULE, *["x"] * inputbox.DIALOG_LINES]), False),     # the rule is not at the bottom
    ("➜  cwd claude", False),
])
def test_cut_is_a_box_taller_than_the_read(text, expected):
    assert inputbox.cut(text) is expected


def test_an_empty_box_is_read_once(home, monkeypatch):
    read, typed = fake_call(monkeypatch, {"200": EMPTY})
    herdr.prompt("s1", "bob", "hello")
    assert read == ["200"] and typed == [["agent", "prompt", "bob", "hello"]]


@pytest.mark.parametrize("screens", [
    {"200": herdr.HerdrError("herdr agent read bob timed out")},
    {"200": "\r\n".join(["  tail of a draft", RULE, "  ⏵⏵ bypass"]), "2000": herdr.HerdrError("timed out")},
    {"200": OSError("no herdr")},
], ids=["first read", "deep read", "no binary"])
def test_a_screen_read_that_times_out_does_not_hold_the_prompt(home, monkeypatch, screens):
    read, typed = fake_call(monkeypatch, screens)
    herdr.prompt("s1", "bob", "hello")
    assert typed == [["agent", "prompt", "bob", "hello"]]
    assert read == list(screens)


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


def test_a_nudge_over_a_draft_claims_nothing(fake_herdr):
    from herdr_kit import inbox
    agents(fake_herdr, DRAFT)
    wake()
    [(path, _)] = inbox.held("s1", "bob")
    before = path.stat()
    with pytest.raises(herdr.InputHeld):
        inbox.nudge("s1", "bob", inbox.held("s1", "bob"))
    after = path.stat()                                 # never moved to read/ and back: the same file, untouched
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    assert not (path.parent / "read" / path.name).exists()
    assert prompts(fake_herdr) == []


def test_a_put_back_that_fails_is_reported_not_swallowed(fake_herdr, monkeypatch):
    from herdr_kit import inbox
    agents(fake_herdr, DRAFT)
    wake()
    [(path, _)] = items = inbox.held("s1", "bob")
    agents(fake_herdr, EMPTY)

    def broken(*a, **kw):
        def no_rename(*a, **kw):
            raise OSError("read-only file system")
        monkeypatch.setattr(inbox.os, "rename", no_rename)        # the claim went; the put-back cannot
        raise herdr.HerdrError("herdr agent prompt bob timed out")
    monkeypatch.setattr(herdr, "prompt", broken)
    count, error = inbox.nudge("s1", "bob", items)
    assert count == 0 and "timed out" in error
    assert "left in read/" in error and path.name in error
    assert (path.parent / "read" / path.name).exists()


def test_a_put_back_reports_whether_it_went(home, tmp_path):
    from herdr_kit import inbox
    d = tmp_path / "box"
    (d / "read").mkdir(parents=True)
    (d / "read" / "1-aa.json").write_text("{}")
    assert inbox.unclaim(d / "1-aa.json") is True and (d / "1-aa.json").exists()
    assert inbox.unclaim(d / "2-bb.json") is False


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
