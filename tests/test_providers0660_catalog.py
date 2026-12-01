# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The generic notice variant of v0.66.0: four catalog ids (English and Polish) for an agent that is no Claude Code
session, and `providers.notice`, which picks them by adapter. Text only; no call site exists in this release."""
import re
from types import SimpleNamespace

import pytest

from herdr_kit import i18n, providers
from test_providers0660_golden import GOLDENS

GENERIC = {
    "handoff.notice_generic": {"from_session", "to_session", "state_file", "id"},
    "handoff.resume_generic": {"from_session", "to_session", "state_file", "id"},
    "restart.prepare_generic": {"why", "state_file", "state_section", "id"},
    "restart.resume_generic": {"state_file", "state_section", "id"},
}
# What exists only in a Claude Code session: a generic text must not name any of it.
CLAUDE_ONLY = re.compile(r"CronList|CronCreate|ListAgents|SendMessage|Monitor|/clear|sub-?agents?", re.I)
# The marker line each generic text carries for the code to read back (the READY line of a prepare, the RESUMED line of a resume).
PROTOCOL = {
    "handoff.notice_generic": "READY-FOR-HANDOFF id={id} work=<yes|no>",
    "handoff.resume_generic": "RESUMED id={id}",
    "restart.prepare_generic": "READY-FOR-RESTART id={id} state=<full path of the state file>",
    "restart.resume_generic": "RESUMED id={id} state={state_file}",
}
GENDERED = re.compile(r"łeś|łaś|łeście|łyście|łem\b|łam\b")


def cfg(language="en"):
    return SimpleNamespace(ui={"language": language})


@pytest.mark.parametrize("msg", sorted(GENERIC))
def test_every_generic_id_exists_in_en_and_pl_with_the_same_placeholders(msg):
    assert msg in i18n.catalog("en") and msg in i18n.catalog("pl")
    for lang in ("en", "pl"):
        assert i18n.placeholders(i18n.message(msg, lang)) == GENERIC[msg], (lang, msg)
    assert i18n.missing("pl") == []


@pytest.mark.parametrize("lang", ["en", "pl"])
def test_generic_texts_name_no_claude_only_feature(lang):
    for msg in GENERIC:
        text = i18n.message(msg, lang)
        assert not CLAUDE_ONLY.search(text), (lang, msg, CLAUDE_ONLY.search(text))
    # positive control: the Claude texts do name them, so the pattern can fail
    assert CLAUDE_ONLY.search(i18n.message("handoff.prepare", lang))
    assert CLAUDE_ONLY.search(i18n.message("handoff.resume", lang))
    assert CLAUDE_ONLY.search(i18n.message("restart.resume_tail", lang))


@pytest.mark.parametrize("lang", ["en", "pl"])
def test_protocol_lines_are_exact(lang):
    # the READY line is a line of its own, as the Claude text has it, so the code's reader takes it
    # (a <description> is translated, a literal choice such as <yes|no> is not: both sides are reduced the way test_i18n does)
    for msg in ("handoff.notice_generic", "restart.prepare_generic"):
        lines = [re.sub(r"<[^>|]*>", "<>", ln) for ln in i18n.message(msg, lang).splitlines()]
        want = re.sub(r"<[^>|]*>", "<>", PROTOCOL[msg])
        assert want in lines, (lang, msg)
        assert not [ln for ln in lines if ln.startswith("READY-FOR-") and ln != want], (lang, msg)
    # the way out of a restart is named with the id, as the Claude text has it
    assert "DEFER-RESTART id={id} reason=" in i18n.message("restart.prepare_generic", lang)
    assert "DEFER-RESTART" not in i18n.message("handoff.notice_generic", lang)            # positive control: only the restart text
    # the RESUMED line is named, with the key names the code reads back
    for msg in ("handoff.resume_generic", "restart.resume_generic"):
        assert PROTOCOL[msg] in i18n.message(msg, lang), (lang, msg)
    # positive control: a line that is not the protocol line is not there
    assert "READY-FOR-HANDOFF id={id} work=yes" not in i18n.message("handoff.notice_generic", lang).splitlines()
    assert "RESUMED id={id} state={state_file}" not in i18n.message("handoff.resume_generic", lang)


@pytest.mark.parametrize("lang", ["en", "pl"])
def test_the_ready_lines_are_read_back_by_the_strict_reader(lang):
    ident = "hk-7"
    for msg, kind, answer in (("handoff.notice_generic", "HANDOFF", "work=yes"),
                              ("restart.prepare_generic", "RESTART", "state=/home/user/notes/state.md")):
        text = i18n.message(msg, lang).format(id=ident, from_session="a", to_session="b", why="w",
                                              state_file="/home/user/notes/state.md", state_section="Background tasks")
        assert providers.strict_ready(text, ident, kind) is None, (lang, msg)          # the echoed notice is no answer
        answered = text + f"\nREADY-FOR-{kind} id={ident} {answer}\n"
        assert providers.strict_ready(answered, ident, kind) is not None, (lang, msg)   # positive control


def test_notice_picks_the_variant_by_adapter():
    bases = {"handoff.prepare": "handoff.notice_generic", "handoff.resume": "handoff.resume_generic",
             "restart.prepare": "restart.prepare_generic", "restart.resume": "restart.resume_generic"}
    for base, generic in bases.items():
        for lang in ("en", "pl"):
            assert providers.notice(cfg(lang), "claude", base) == i18n.message(base, lang), (base, lang)
            for kind in ("codex", "gemini", "sandbox-kind", "none"):
                assert providers.notice(cfg(lang), kind, base) == i18n.message(generic, lang), (kind, base, lang)
        assert providers.notice(cfg(), "codex", base) != providers.notice(cfg(), "claude", base)
    # an id with no alias takes the suffix: a Claude id that has a generic twin of the same name
    assert providers.notice(cfg(), "codex", "restart.resume") == i18n.message("restart.resume_generic")


def test_an_old_catalog_id_text_is_unchanged():
    for lang in ("en", "pl"):
        golden = GOLDENS[f"catalog:{lang}"]
        actual = i18n.catalog(lang)
        assert golden and {k: actual.get(k) for k in golden} == golden, lang
        assert not set(GENERIC) & set(golden), lang                                  # the new ids are additions, not rewrites


def test_pl_texts_use_neutral_forms():
    for msg in GENERIC:
        assert not GENDERED.search(i18n.message(msg, "pl")), msg
    # positive control: the pattern catches a gendered second-person past tense
    for word in ("zatrzymałeś", "zostawiłaś", "widziałem", "zrobiłam"):
        assert GENDERED.search(word), word
