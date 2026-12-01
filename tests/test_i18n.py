# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Message catalogs (lib/herdr_kit/locales) and `[ui] language`.

- With `language = "pl"` every agent prompt is the Polish text herdr-kit sent before the catalogs, byte for byte.
- Without it the prompts are English and carry the same protocol markers the code reads back.
- Every catalog has only ids of the base catalog (en), with the same placeholders and the same markers.
- A message missing from a catalog is English, with a warning; an unknown language is a config error.
"""
import re
import shutil

import pytest
from rename_stable import pinned_sha

from herdr_kit import compact, config, handoff, i18n, msgpolicy, restart

# sha256 of the Polish texts in config.py and restart.py before the catalogs (main 44ba788).
BEFORE = {
    "compact.prepare": "3aca1ec45518abe6fdbbeecc422a6b2bab6b9a57a6aaf959544ef854c3cd96af",
    "compact.resume": "e62b99c0512eddea95cd6e6796cc1b1e8b35743d4267c54398eaa4d31116d9d3",
    "restart.prepare": "255ddd91fda909fa70befb12861b5f32716eff45901e7a4f65cf139e3edd6255",   # 0.10.4: no decision id
    "restart.resume": "5505796fbe52aaceee884b0fd3c0acafea94ad1a8747847cb5659c9978593cbd",
    "restart.resume_tail": "75371ec29fd0e947fe0baacaa04f21584237f1f32cfc808316b443e65d7a2652",   # 0.10.4: no measurement note
    "restart.state_section": "643d0635314b1ddc2f7cdff1d5b318243db6d48fe699947861a09c45a25c0878",
    "restart.age_reason": "62a2b67d93b9e31ca1776ac22ebb488c35badf3061cbe8cf990eb9bc8f9dc80d",
}
# Where each message ends up in the loaded config.
COMPACT_KEYS = {"compact.prepare": "prepare_template", "compact.resume": "resume_template"}
# Since the continue step (after /compact): its template, and the catalog-only line put before it for an agent
# with a start prompt.
CONTINUE_KEYS = {"compact.continue": "continue_template"}
CATALOG_ONLY = {"compact.continue_start", "compact.continue_deferred", "dialogs.report", "dialogs.question", "dialogs.unknown", "inbox.delivered", "inbox.wake",
    "inbox.more", "inbox.too_big", "handoff.resume_fresh", "handoff.interrupted",
    "handoff.moved_note", "handoff.first_step", "handoff.wake_skill", "crons.list_first", "crons.recreate", "crons.missing",
    "priorities.header", "priorities.yours", "priorities.first", "priorities.others", "priorities.none", "priorities.row",
    "priorities.row_undated", "priorities.marker", "priorities.left_out", "priorities.unavailable",
    "priorities.reported", "start.prompt_file",
    "restart.no_transcript", "crons_state.warn", "migrate.prepare", "migrate.prepare_fresh",
    "handoff.notice_generic", "handoff.resume_generic", "restart.prepare_generic", "restart.resume_generic"}
# --fresh came after the catalogs (0.52.0): its texts have no "before" to match.
RESTART_AFTER = {"restart.prepare_fresh", "restart.resume_new", "restart.resume_new_tail"}
RESTART_KEYS = {m: k for k, m in restart.MESSAGES.items()}
HANDOFF_KEYS = {m: k for k, m in handoff.MESSAGES.items()}

MARKER = re.compile(r"\b(READY-FOR-COMPACT|DEFER-COMPACT|READY-FOR-RESTART|DEFER-RESTART|READY-FOR-HANDOFF"
                    r"|DEFER-HANDOFF|RESUMED) id=\{id\}"
                    r"((?: [a-z_]+=(?:<[^>]*>|\S+))*)")
LITERALS = ("/clear", "--resume", "CronList", "CronCreate", "mode=clear", "mode=compact", "herdr-kit compact",
            "herdr-kit restart", "herdr-kit handoff", "Monitor")


def sha(text):
    """The pin, taken before any rename of the project (tests/rename_stable.py)."""
    return pinned_sha(text)


def prompts(cfg):
    """{message id: text} of every agent prompt the loaded config uses."""
    rule = compact.rule_for(cfg.compact, "s1", "api")
    return {**{m: rule[k] for m, k in COMPACT_KEYS.items()},
            **{m: cfg.restart[k] for m, k in RESTART_KEYS.items() if m not in RESTART_AFTER}}


def skeleton(text):
    """The machine-read part of a prompt: each marker with its key names and literal values, and each command in
    backticks, with <descriptions> (translated) reduced to <>."""
    def value(v):
        return v if not v.startswith("<") or "|" in v else "<>"
    marks = [(name, tuple(f"{k}={value(v)}" for k, v in re.findall(r"([a-z_]+)=(<[^>]*>|\S+)", rest)))
             for name, rest in MARKER.findall(text)]
    commands = [re.sub(r"<[^>]*>", "<>", c) for c in re.findall(r"`([^`]+)`", text)]
    return marks, commands, [w for w in LITERALS if w in text]


@pytest.fixture
def fresh_catalogs():
    i18n.catalog.cache_clear()
    yield
    i18n.catalog.cache_clear()


# --- the owner's language keeps today's prompts ---------------------------------------------------------

def test_polish_prompts_are_byte_for_byte_the_texts_before(home, write_config):
    write_config('[ui]\nlanguage = "pl"\n')
    cfg = config.load()
    assert cfg.ui == {"language": "pl"}
    assert {m: sha(t) for m, t in prompts(cfg).items()} == BEFORE
    assert {m: sha(i18n.message(m, "pl")) for m in BEFORE} == BEFORE
    assert not cfg.warnings


def test_polish_with_rules_and_old_keys(home, write_config):
    write_config('[ui]\nlanguage = "pl"\n[compact]\nenabled = true\n[[compact.rule]]\nagents = ["api"]\n'
                 'soft_threshold = "50%"\n')
    assert {m: sha(t) for m, t in prompts(config.load()).items()} == BEFORE


def test_explicit_templates_win_over_the_catalog(home, write_config):
    write_config('[ui]\nlanguage = "pl"\n[compact]\nprepare_template = "MINE {id}"\n'
                 '[[compact.rule]]\nagents = ["api"]\nresume_template = "RULE {id}"\n'
                 '[restart]\nstate_section = "Jobs"\nresume_tail_template = " T {id}"\n')
    cfg = config.load()
    got = prompts(cfg)
    assert got["compact.prepare"] == "MINE {id}" and got["compact.resume"] == "RULE {id}"
    assert got["restart.state_section"] == "Jobs" and got["restart.resume_tail"] == " T {id}"
    assert sha(got["restart.prepare"]) == BEFORE["restart.prepare"]          # the rest still from the catalog


@pytest.mark.parametrize("lang", ["en", "pl"])
def test_continue_template_follows_the_language_and_an_explicit_key_wins(home, write_config, lang):
    write_config(f'[ui]\nlanguage = "{lang}"\n')
    rule = compact.rule_for(config.load().compact, "s1", "api")
    assert rule["continue_template"] == i18n.message("compact.continue", lang)
    assert rule["continue_after_compact"] is True
    write_config(f'[ui]\nlanguage = "{lang}"\n[compact]\ncontinue_template = "MINE {{state_file_latest}}"\n')
    assert compact.rule_for(config.load().compact, "s1", "api")["continue_template"] == "MINE {state_file_latest}"


@pytest.mark.parametrize("lang", i18n.available())
def test_continue_texts_name_the_state_file_and_the_start_prompt(lang):
    text = i18n.message("compact.continue", lang)
    assert "{state_file_latest}" in text and "/compact" in text and "CronList" in text and "CronCreate" in text
    assert i18n.placeholders(i18n.message("compact.continue_start", lang)) == {"start_prompt"}
    assert not i18n.message("compact.continue_start", lang).startswith("/")


MIGRATE = ("migrate.prepare", "migrate.prepare_fresh")


@pytest.mark.parametrize("lang", i18n.available())
@pytest.mark.parametrize("msg", MIGRATE)
def test_migrate_notice_keeps_both_markers_and_says_from_keeps_running(lang, msg):
    text = i18n.message(msg, lang)
    assert "READY-FOR-HANDOFF id={id} work=<yes|no>" in text and "DEFER-HANDOFF id={id}" in text
    assert "cannot be deferred" not in text and "cannot be declined" not in text
    assert i18n.placeholders(text) == i18n.placeholders(i18n.message(msg.replace("migrate", "handoff"), "en")) \
        == {"from_session", "to_session", "state_file", "id"}
    assert text.count("{from_session}") >= 2 and "herdr-kit migrate" in text      # <from> is named, and keeps running


def test_the_english_migrate_notice_says_who_stays_and_that_nobody_is_interrupted():
    for msg in MIGRATE:
        text = i18n.message(msg, "en")
        assert "{from_session} keeps running and only this agent moves" in text
        assert "nothing is stopped until you answer" in text and "never interrupted" in text


def test_polish_migrate_texts_are_gender_neutral():
    for m in MIGRATE:
        assert not re.search(r"łeś|łaś|łem|łam", i18n.message(m, "pl")), m
        assert "Sesja {from_session} działa dalej" in i18n.message(m, "pl")


def test_polish_continue_texts_are_gender_neutral():
    for m in ("compact.continue", "compact.continue_start", "compact.continue_deferred", "dialogs.report", "dialogs.question",
              "dialogs.unknown"):
        assert not re.search(r"łeś|łaś|łem|łam", i18n.message(m, "pl")), m


# --- English base ---------------------------------------------------------------------------------------

def test_default_language_is_english(home, write_config):
    write_config("")
    cfg = config.load()
    assert cfg.ui == {"language": "en"}
    got = prompts(cfg)
    assert got == {m: i18n.message(m, "en") for m in BEFORE}
    assert all(t.isascii() for t in got.values())
    assert got["restart.state_section"] == "Background tasks"
    assert config.COMPACT_RULE["prepare_template"] == got["compact.prepare"]       # the code default is English
    assert restart.DEFAULTS == {k: got.get(m) or i18n.message(m, "en") for m, k in RESTART_KEYS.items()}


def test_english_catalog_is_english():
    text = (i18n.LOCALES / "en.toml").read_text(encoding="utf-8")
    assert text.isascii()


@pytest.mark.parametrize("lang", i18n.available())
def test_markers_are_the_same_in_every_language(lang):
    for m in i18n.catalog(lang):
        assert skeleton(i18n.message(m, lang)) == skeleton(i18n.message(m, "en")), (lang, m)


@pytest.mark.parametrize("lang", i18n.available())
def test_answers_to_each_language_parse(lang, tmp_path):
    """The marker lines of each catalog, filled in as an agent would, match what compact.py and restart.py read."""
    text = i18n.message("compact.prepare", lang)
    ready = re.search(r"READY-FOR-COMPACT id=\{id\} mode=<clear\|compact> state=<[^>]*>", text).group(0)
    defer = re.search(r"DEFER-COMPACT id=\{id\} for=<[^>]*> reason=<[^>]*>", text).group(0)
    line = ready.replace("{id}", "ab12").replace("<clear|compact>", "clear").split(" state=")[0] + " state=/x/s.md"
    rx = re.compile(r"READY-FOR-COMPACT\s+id=ab12\s+mode=(clear|compact)\s+state=(\S+)"
                    r"|DEFER-COMPACT\s+id=ab12\s+for=(\d+)\s*(?:min)?\s+reason=(\S+)")
    assert rx.search(line).groups()[:2] == ("clear", "/x/s.md")
    assert defer.startswith("DEFER-COMPACT id={id} for=<") and " reason=<" in defer
    for m in ("compact.resume", "restart.resume_tail"):
        assert "RESUMED id={id} state={state_file}" in i18n.message(m, lang)
    prep = i18n.message("restart.prepare", lang)
    assert "READY-FOR-RESTART id={id} state=<" in prep and "DEFER-RESTART id={id} reason=<" in prep


@pytest.mark.parametrize("lang", i18n.available())
def test_state_section_is_named_in_the_prompts_of_the_same_language(lang):
    section = i18n.message("restart.state_section", lang)
    for m in ("compact.prepare", "compact.resume", "compact.continue", "restart.prepare", "restart.resume", "restart.resume_tail",
              "handoff.prepare", "handoff.resume", "handoff.resume_tail"):
        assert section in i18n.message(m, lang), (lang, m)


# --- catalogs ---------------------------------------------------------------------------------------------

def test_catalogs_available():
    assert i18n.DEFAULT == "en" and {"en", "pl"} <= set(i18n.available())


@pytest.mark.parametrize("lang", i18n.available())
def test_catalog_ids_and_placeholders_match_english(lang):
    base, cat = i18n.catalog("en"), i18n.catalog(lang)
    assert set(cat) <= set(base), f"{lang}: ids not in en.toml: {sorted(set(cat) - set(base))}"
    for m, text in cat.items():
        assert i18n.placeholders(text) == i18n.placeholders(base[m]), (lang, m)
        assert text.strip(), (lang, m)


def test_pl_is_complete():
    assert i18n.missing("pl") == []


def test_every_english_message_is_used():
    used = set(COMPACT_KEYS) | set(CONTINUE_KEYS) | CATALOG_ONLY | set(RESTART_KEYS) | set(HANDOFF_KEYS)
    used |= {"msg_policy.snippet"} | {f"msg_policy.kind_{k.lower()}" for k in msgpolicy.KIND_NAMES}
    assert set(i18n.catalog("en")) == used


# --- config -----------------------------------------------------------------------------------------------

def test_unknown_language_is_a_config_error_listing_the_available(home, write_config):
    write_config('[ui]\nlanguage = "xx"\n')
    with pytest.raises(config.ConfigError) as e:
        config.load()
    assert "ui.language = 'xx': use one of 'en', 'pl'" in str(e.value)
    write_config('[ui]\nlanguage = "pl"\ncolour = "blue"\n')
    with pytest.raises(config.ConfigError) as e:
        config.load()
    assert "[ui]: unknown key(s) colour" in str(e.value)
    write_config('ui = "pl"\n')
    with pytest.raises(config.ConfigError) as e:
        config.load()
    assert "[ui]: use a table" in str(e.value)


def test_missing_message_falls_back_to_english_with_a_warning(home, write_config, monkeypatch, tmp_path,
                                                              fresh_catalogs):
    locales = tmp_path / "locales"
    locales.mkdir()
    shutil.copy(i18n.LOCALES / "en.toml", locales / "en.toml")
    (locales / "xx.toml").write_text('[restart]\nstate_section = "Taches"\n')
    monkeypatch.setattr(i18n, "LOCALES", locales)
    write_config('[ui]\nlanguage = "xx"\n')
    cfg = config.load()
    got = prompts(cfg)
    assert got["restart.state_section"] == "Taches"
    assert got["restart.prepare"] == i18n.message("restart.prepare", "en")
    assert [w for w in cfg.warnings if "ui.language = 'xx': no translation for " in w and "compact.prepare," in w]


def test_language_is_a_user_key(home, write_config):
    """An include file cannot set it (the prompts go to running agents), nor the machine file."""
    cfgdir = config.config_path().parent
    cfgdir.mkdir(parents=True, exist_ok=True)
    (cfgdir / "team.toml").write_text('[ui]\nlanguage = "pl"\n')
    write_config('version = 2\ninclude = ["team.toml"]\n')
    with pytest.raises(config.ConfigError) as e:
        config.load()
    assert "sets ui.language" in str(e.value)
    (cfgdir / "team.toml").unlink()
    write_config('version = 2\n')
    (cfgdir / "machine.toml").write_text('[ui]\nlanguage = "pl"\n')
    with pytest.raises(config.ConfigError) as e:
        config.load()
    assert "sets ui.language: not a machine-scoped key" in str(e.value)

