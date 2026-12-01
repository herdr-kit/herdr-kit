# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""[handoff]: the texts hk handoff sends, additive since 0.10.0. An absent section is the catalog of [ui] language;
a key set wins; templates are validated like [restart]'s."""
import pytest

from herdr_kit import config, handoff, i18n, keys, projectfiles


def test_absent_section_is_the_catalog_of_the_language(home, write_config):
    write_config("")
    cfg = config.load()
    assert cfg.handoff == handoff.defaults("en") == handoff.DEFAULTS == config.handoff_defaults()
    assert set(cfg.handoff) == {"prepare_template", "resume_template", "resume_tail_template", "cancel_template",
                               "prepare_fresh_template", "fresh_template", "conversation", "start_batch"}
    write_config('[ui]\nlanguage = "pl"\n')
    assert config.load().handoff == handoff.defaults("pl") != handoff.DEFAULTS


def test_handoff_section_parses_and_validates(home, write_config):
    write_config('[handoff]\nprepare_template = "P {from_session} {to_session} {id} {state_file} {state_section}"\n')
    cfg = config.load()
    assert cfg.handoff["prepare_template"].startswith("P {from_session}")
    assert cfg.handoff["resume_template"] == handoff.DEFAULTS["resume_template"]      # the others keep their defaults
    write_config('[handoff]\nprepare_template = "P {colour}"\nresume_template = ""\ncolour = 1\n')
    with pytest.raises(config.ConfigError) as e:
        config.load()
    text = str(e.value)
    assert "handoff.prepare_template: bad placeholder" in text and "handoff.resume_template: use a non-empty" in text
    assert "[handoff]: unknown key(s) colour" in text
    write_config('handoff = "x"\n')
    with pytest.raises(config.ConfigError) as e:
        config.load()
    assert "[handoff]: use a table" in str(e.value)


def test_handoff_keys_act_on_running_agents():
    assert keys.classify("handoff.prepare_template")[0] == "daemon"
    assert "handoff" in projectfiles.FORBIDDEN


@pytest.mark.parametrize("lang", i18n.available())
def test_protocol_lines_in_every_language(lang):
    texts = handoff.defaults(lang)
    assert "READY-FOR-HANDOFF id={id} work=<yes|no>\n" in texts["prepare_template"]
    assert "DEFER" not in texts["prepare_template"]           # the move is not optional (2026-10-14)
    assert "RESUMED id={id}" in texts["resume_tail_template"]
    assert "ListAgents" in texts["resume_template"] and "ListAgents" in i18n.message("handoff.resume_fresh", lang)
    assert "CronList" in texts["resume_tail_template"] and "CronCreate" in texts["resume_tail_template"]
    tail = texts["resume_tail_template"]
    assert tail.index("CronList") < tail.index("CronCreate") and "--resume" in tail, lang    # crons may come back
    assert "crony sesji nie przechodzą" not in texts["prepare_template"]
    section = i18n.message("restart.state_section", lang)
    assert all(section in texts[k] for k in ("prepare_template", "resume_template", "resume_tail_template")), lang
    assert "{why}" in texts["cancel_template"] and "{from_session}" in texts["cancel_template"]


@pytest.mark.parametrize("key, text, bad", [
    ("prepare_template", "P {why}", "why"),                   # {why} exists only when a handoff is cancelled
    ("resume_template", "R {why}", "why"),
    ("resume_tail_template", "T {why}", "why"),
    ("cancel_template", "C {state_file}", "state_file"),      # cancelled: no state file was agreed, no id is asked
    ("cancel_template", "C {state_file_latest}", "state_file_latest"),
    ("cancel_template", "C {id}", "id"),
])
def test_placeholders_are_checked_per_template(home, write_config, key, text, bad):
    write_config(f'[handoff]\n{key} = "{text}"\n')
    with pytest.raises(config.ConfigError) as e:
        config.load()
    assert f"handoff.{key}: bad placeholder ('{bad}')" in str(e.value)


def test_each_template_loads_with_its_own_placeholders(home, write_config):
    write_config('[handoff]\n'
                 'prepare_template = "P {state_file} {state_file_latest} {id} {from_session} {to_session}"\n'
                 'resume_tail_template = "T {id} {state_file} {state_section}"\n'
                 'cancel_template = "C {why} {agent} {session} {project} {from_session} {to_session} {now:%H:%M}"\n')
    cfg = config.load()
    assert cfg.handoff["cancel_template"].startswith("C {why}")


def test_conversation_is_fresh_by_default_and_validated(home, write_config):
    write_config("")
    assert config.load().handoff["conversation"] == "fresh"
    write_config('[handoff]\nconversation = "resume"\n')
    assert config.load().handoff["conversation"] == "resume"
    write_config('[handoff]\nconversation = "keep"\n')
    with pytest.raises(config.ConfigError) as e:
        config.load()
    assert 'handoff.conversation: use "fresh" or "resume"' in str(e.value)


@pytest.mark.parametrize("lang", i18n.available())
def test_the_fresh_texts_in_every_language(lang):
    texts = handoff.defaults(lang)
    section = i18n.message("restart.state_section", lang)
    for k in ("prepare_fresh_template", "fresh_template"):
        assert section in texts[k] and "{state_file}" in texts[k], (lang, k)
    assert "READY-FOR-HANDOFF id={id} work=<yes|no>\n" in texts["prepare_fresh_template"]
    assert "{transcript}" in texts["fresh_template"] and "ListAgents" in texts["fresh_template"]
    assert i18n.message("handoff.first_step", lang) in texts["prepare_fresh_template"]
    assert i18n.message("handoff.first_step", lang) in texts["fresh_template"]


@pytest.mark.parametrize("lang", i18n.available())
def test_ready_line_with_work_flag_in_every_language(lang):
    texts = handoff.defaults(lang)
    for key in ("prepare_template", "prepare_fresh_template"):
        assert "READY-FOR-HANDOFF id={id} work=<yes|no>\n" in texts[key], (lang, key)
        assert "work=yes" in texts[key], (lang, key)
    assert "{skill}" in i18n.message("handoff.wake_skill", lang)
