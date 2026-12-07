# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""[repo_hygiene]: the daemon walks the repos of the configured organisations (config table)."""
from pathlib import Path

import pytest

from herdr_kit import config

ROOT = Path(__file__).resolve().parents[1]

PROJ = '''
[[project]]
name = "x"
path = "{home}"
'''

FULL = '''
[repo_hygiene]
enabled = true
every_minutes = 60
orgs = ["acme", "acme-labs"]
notify = "agent-b"
pr_open_hours = 24
red_check_hours = 12
bot_duplicates = 3
dedup_hours = 6
skip_repos = ["acme/archive-*"]
[[repo_hygiene.owner]]
repo = "acme/widgets"
agent = "agent-a"
[[repo_hygiene.owner]]
repo = "acme/*"
agent = "agent-c"
'''


def load(write_config, home, extra=""):
    write_config(PROJ.format(home=home) + extra)
    return config.load()


def load_error(write_config, home, extra=""):
    with pytest.raises(config.ConfigError) as e:
        load(write_config, home, extra)
    return "\n".join(e.value.errors)


def test_defaults_are_off(home, write_config):
    rh = load(write_config, home).repo_hygiene
    assert rh == {"enabled": False, "every_minutes": 120, "orgs": [], "notify": "hq", "pr_open_hours": 48,
                  "red_check_hours": 24, "bot_duplicates": 2, "dedup_hours": 24, "skip_repos": [], "owners": []}


def test_valid_table_loads(home, write_config):
    rh = load(write_config, home, FULL).repo_hygiene
    assert rh["enabled"] is True and rh["every_minutes"] == 60 and rh["orgs"] == ["acme", "acme-labs"]
    assert (rh["notify"], rh["pr_open_hours"], rh["red_check_hours"], rh["bot_duplicates"], rh["dedup_hours"]) == \
        ("agent-b", 24, 12, 3, 6)
    assert rh["skip_repos"] == ["acme/archive-*"]
    assert rh["owners"] == [{"repo": "acme/widgets", "agent": "agent-a"}, {"repo": "acme/*", "agent": "agent-c"}]


def test_notify_may_be_empty(home, write_config):
    assert load(write_config, home, '[repo_hygiene]\nnotify = ""\n').repo_hygiene["notify"] == ""


def test_unknown_key_is_an_error(home, write_config):
    assert "[repo_hygiene]: unknown key(s) foo" in load_error(write_config, home, "[repo_hygiene]\nfoo = 1\n")


@pytest.mark.parametrize("extra, text", [
    ('[repo_hygiene]\nenabled = "yes"\n', "repo_hygiene.enabled"),
    ('[repo_hygiene]\nevery_minutes = 0\n', "repo_hygiene.every_minutes"),
    ('[repo_hygiene]\npr_open_hours = true\n', "repo_hygiene.pr_open_hours"),
    ('[repo_hygiene]\nbot_duplicates = 0\n', "repo_hygiene.bot_duplicates"),
    ('[repo_hygiene]\norgs = "x"\n', "repo_hygiene.orgs"),
    ('[repo_hygiene]\norgs = ["a/b"]\n', "repo_hygiene.orgs"),
    ('[repo_hygiene]\nnotify = "a/b"\n', "repo_hygiene.notify"),
    ('[repo_hygiene]\nskip_repos = "acme/x"\n', "repo_hygiene.skip_repos"),
    ('[repo_hygiene]\n[[repo_hygiene.owner]]\nrepo = "acme/*"\n', "repo_hygiene.owner[0].agent"),
    ('[repo_hygiene]\n[[repo_hygiene.owner]]\nagent = "agent-a"\n', "repo_hygiene.owner[0].repo"),
    ('[repo_hygiene]\n[[repo_hygiene.owner]]\nrepo = "acme/*"\nagent = "s/a"\n', "repo_hygiene.owner[0].agent"),
    ('[repo_hygiene]\n[[repo_hygiene.owner]]\nrepo = "acme/*"\nagent = "agent-a"\nx = 1\n', "unknown key"),
])
def test_bad_types(home, write_config, extra, text):
    assert text in load_error(write_config, home, extra)


@pytest.mark.parametrize("name", ["-x", ".", "..", "a.b", "_a", "a_", "x-", "-", "", "a b", "a/b", "é", "a--b", "a" * 40])
def test_an_org_name_must_be_a_github_name(home, write_config, name):
    assert "repo_hygiene.orgs" in load_error(write_config, home, f'[repo_hygiene]\norgs = ["{name}"]\n')


@pytest.mark.parametrize("name", ["a", "acme", "acme-labs", "A1-b2", "9lives", "x-y-z", "alice_acme", "a" * 39])
def test_an_org_name_of_letters_digits_and_inner_hyphens_is_accepted(home, write_config, name):
    assert load(write_config, home, f'[repo_hygiene]\norgs = ["{name}"]\n').repo_hygiene["orgs"] == [name]


def test_the_org_error_names_the_allowed_characters(home, write_config):
    text = load_error(write_config, home, '[repo_hygiene]\norgs = ["-x"]\n')
    assert "letters, digits and hyphens" in text and "not at the start or the end" in text
    assert "no double hyphen" in text and "39" in text


def test_every_key_has_a_trust_level():
    table = (ROOT / "docs" / "reference" / "trust-levels.md").read_text(encoding="utf-8")
    for key in ("repo_hygiene", "repo_hygiene.enabled", "repo_hygiene.every_minutes", "repo_hygiene.orgs",
                "repo_hygiene.notify", "repo_hygiene.pr_open_hours", "repo_hygiene.red_check_hours",
                "repo_hygiene.bot_duplicates", "repo_hygiene.dedup_hours", "repo_hygiene.skip_repos",
                "repo_hygiene.owner", "repo_hygiene.owner.repo", "repo_hygiene.owner.agent"):
        assert f"| `{key}` | user | never |" in table, key
