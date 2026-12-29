# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""[alarm_bridge]: the daemon turns open alarm issues and failed deploy runs into wakes (config table)."""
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
[alarm_bridge]
enabled = true
every_minutes = 10
orgs = ["acme", "acme-labs"]
label = "ops:alert"
authors = ["github-actions[bot]", "alice"]
ignore_actors = ["renovate[bot]"]
workflows = ["Deploy", "release-*"]
rewake_minutes = 30
escalate_minutes = 90
max_age_days = 7
backlog_hours = 0
notify = "agent-b"
skip_repos = ["acme/archive-*"]
[[alarm_bridge.owner]]
repo = "acme/widgets"
workflow = "prod-*.yml"
agent = "agent-a"
[[alarm_bridge.owner]]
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


SCHEDULE_DEFAULTS = {"enabled": False, "every_hours": 24, "grace_hours": 6, "streak": 2, "skip": [], "jobs": []}


def test_defaults_are_off(home, write_config):
    ab = load(write_config, home).alarm_bridge
    assert ab == {"enabled": False, "every_minutes": 5, "orgs": [], "label": "agent-alert",
                  "authors": ["github-actions[bot]"], "ignore_actors": ["github-actions[bot]"],
                  "workflows": ["Prod Redeploy", "deploy-*"], "rewake_minutes": 60, "escalate_minutes": 120,
                  "max_age_days": 14, "backlog_hours": 24, "reescalate_hours": 0, "notify": "hq", "skip_repos": [], "owners": [],
                  "probes": [], "schedule": SCHEDULE_DEFAULTS}


def test_defaults_are_fresh_lists():
    a, b = config.alarm_bridge_defaults(), config.alarm_bridge_defaults()
    a["authors"].append("x")
    assert b["authors"] == ["github-actions[bot]"]


def test_valid_table_loads(home, write_config):
    ab = load(write_config, home, FULL).alarm_bridge
    assert ab["enabled"] is True and ab["every_minutes"] == 10 and ab["orgs"] == ["acme", "acme-labs"]
    assert (ab["label"], ab["authors"], ab["ignore_actors"], ab["workflows"]) == \
        ("ops:alert", ["github-actions[bot]", "alice"], ["renovate[bot]"], ["Deploy", "release-*"])
    assert (ab["rewake_minutes"], ab["escalate_minutes"], ab["max_age_days"], ab["backlog_hours"]) == (30, 90, 7, 0)
    assert ab["notify"] == "agent-b" and ab["skip_repos"] == ["acme/archive-*"]
    assert ab["owners"] == [{"repo": "acme/widgets", "workflow": "prod-*.yml", "agent": "agent-a"},
                            {"repo": "acme/*", "workflow": None, "agent": "agent-c"}]


def test_notify_may_be_empty(home, write_config):
    assert load(write_config, home, '[alarm_bridge]\nnotify = ""\n').alarm_bridge["notify"] == ""


def test_unknown_key_is_an_error(home, write_config):
    assert "[alarm_bridge]: unknown key(s) foo" in load_error(write_config, home, "[alarm_bridge]\nfoo = 1\n")


OWNER = '[alarm_bridge]\n[[alarm_bridge.owner]]\n'


@pytest.mark.parametrize("extra, text", [
    ('[alarm_bridge]\nenabled = "yes"\n', "alarm_bridge.enabled"),
    ('[alarm_bridge]\nevery_minutes = 0\n', "alarm_bridge.every_minutes"),
    ('[alarm_bridge]\nrewake_minutes = 0\n', "alarm_bridge.rewake_minutes"),
    ('[alarm_bridge]\nescalate_minutes = true\n', "alarm_bridge.escalate_minutes"),
    ('[alarm_bridge]\nmax_age_days = 0\n', "alarm_bridge.max_age_days"),
    ('[alarm_bridge]\nbacklog_hours = -1\n', "alarm_bridge.backlog_hours"),
    ('[alarm_bridge]\nreescalate_hours = -1\n', "alarm_bridge.reescalate_hours: use a whole number, 0 or more"),
    ('[alarm_bridge]\nreescalate_hours = 1.5\n', "alarm_bridge.reescalate_hours"),
    ('[alarm_bridge]\nreescalate_hours = true\n', "alarm_bridge.reescalate_hours"),
    ('[alarm_bridge]\norgs = ["a--b"]\n', "alarm_bridge.orgs"),
    ('[alarm_bridge]\norgs = "acme"\n', "alarm_bridge.orgs"),
    ('[alarm_bridge]\nlabel = "a b"\n', "alarm_bridge.label"),
    ('[alarm_bridge]\nlabel = ""\n', "alarm_bridge.label"),
    ('[alarm_bridge]\nlabel = "' + "a" * 51 + '"\n', "alarm_bridge.label"),
    ('[alarm_bridge]\nauthors = ["x y"]\n', "alarm_bridge.authors"),
    ('[alarm_bridge]\nignore_actors = "x"\n', "alarm_bridge.ignore_actors"),
    ('[alarm_bridge]\nworkflows = [""]\n', "alarm_bridge.workflows"),
    ('[alarm_bridge]\nnotify = "a/b"\n', "alarm_bridge.notify"),
    ('[alarm_bridge]\nskip_repos = "acme/x"\n', "alarm_bridge.skip_repos"),
    (OWNER + 'repo = "acme/*"\n', "alarm_bridge.owner[0].agent"),
    (OWNER + 'agent = "agent-a"\n', "alarm_bridge.owner[0].repo"),
    (OWNER + 'repo = "acme/*"\nagent = "s/a"\n', "alarm_bridge.owner[0].agent"),
    (OWNER + 'repo = "acme/*"\nworkflow = ""\nagent = "agent-a"\n', "alarm_bridge.owner[0].workflow"),
    (OWNER + 'repo = "acme/*"\nagent = "agent-a"\nx = 1\n', "alarm_bridge.owner[0]: unknown key(s) x"),
])
def test_bad_types(home, write_config, extra, text):
    assert text in load_error(write_config, home, extra)


@pytest.mark.parametrize("login", ["github-actions[bot]", "alice", "A-1", "dependabot[bot]"])
def test_a_login_or_a_bot_login_is_accepted(home, write_config, login):
    ab = load(write_config, home, f'[alarm_bridge]\nauthors = ["{login}"]\nignore_actors = ["{login}"]\n').alarm_bridge
    assert ab["authors"] == [login] and ab["ignore_actors"] == [login]


def test_reescalate_hours_loads(home, write_config):
    assert load(write_config, home, "[alarm_bridge]\nreescalate_hours = 48\n").alarm_bridge["reescalate_hours"] == 48


def test_escalate_must_exceed_rewake(home, write_config):
    text = load_error(write_config, home, '[alarm_bridge]\nrewake_minutes = 60\nescalate_minutes = 60\n')
    assert "alarm_bridge.escalate_minutes: use more than rewake_minutes (60)" in text
    ab = load(write_config, home, '[alarm_bridge]\nrewake_minutes = 60\nescalate_minutes = 61\n').alarm_bridge
    assert (ab["rewake_minutes"], ab["escalate_minutes"]) == (60, 61)


def test_escalate_is_checked_against_the_default_rewake(home, write_config):
    assert "use more than rewake_minutes (60)" in load_error(write_config, home, '[alarm_bridge]\nescalate_minutes = 30\n')
    assert "use more than rewake_minutes (150)" in load_error(write_config, home, '[alarm_bridge]\nrewake_minutes = 150\n')


def test_every_key_has_a_trust_level():
    table = (ROOT / "docs" / "reference" / "trust-levels.md").read_text(encoding="utf-8")
    for key in ("alarm_bridge", *(f"alarm_bridge.{k}" for k in (
            "enabled", "every_minutes", "orgs", "label", "authors", "ignore_actors", "workflows", "rewake_minutes",
            "escalate_minutes", "max_age_days", "backlog_hours", "reescalate_hours", "notify", "skip_repos", "owner",
            "owner.repo",
            "owner.workflow", "owner.agent", "probe", "probe.name", "probe.url", "probe.reference_url", "probe.agent",
            "probe.equals", "probe.same", "probe.after"))):
        assert f"| `{key}` | user | never |" in table, key


def test_workflows_and_skip_repos_are_stored_stripped(home, write_config):
    ab = load(write_config, home, '[alarm_bridge]\nworkflows = [" Prod Redeploy "]\nskip_repos = ["acme/attic  "]\n').alarm_bridge
    assert ab["workflows"] == ["Prod Redeploy"] and ab["skip_repos"] == ["acme/attic"]


SCHEDULE = """
[alarm_bridge.schedule]
enabled = true
every_hours = 12
grace_hours = 3
streak = 3
[[alarm_bridge.schedule.skip]]
repo = "acme/widgets"
reasons = ["red", "missed"]
[[alarm_bridge.schedule.skip]]
repo = "acme/attic-*"
[[alarm_bridge.schedule.job]]
repo = "acme/*"
workflow = "nightly.yml"
job = "full *"
"""


def test_schedule_defaults(home, write_config):
    assert load(write_config, home).alarm_bridge["schedule"] == SCHEDULE_DEFAULTS
    a, b = config.alarm_bridge_defaults(), config.alarm_bridge_defaults()
    a["schedule"]["skip"].append("x")
    assert b["schedule"] == SCHEDULE_DEFAULTS


def test_schedule_values_and_jobs(home, write_config):
    assert load(write_config, home, SCHEDULE).alarm_bridge["schedule"] == {
        "enabled": True, "every_hours": 12, "grace_hours": 3, "streak": 3,
        "skip": [{"repo": "acme/widgets", "reasons": ["red", "missed"]},
                 {"repo": "acme/attic-*", "reasons": ["red", "missed", "skipped"]}],
        "jobs": [{"repo": "acme/*", "workflow": "nightly.yml", "job": "full *"}]}


SKIP = "[[alarm_bridge.schedule.skip]]\n"
JOB = "[[alarm_bridge.schedule.job]]\n"


@pytest.mark.parametrize("extra, text", [
    ("[alarm_bridge]\nschedule = 1\n", "alarm_bridge.schedule"),
    ("[alarm_bridge.schedule]\nfoo = 1\n", "[alarm_bridge.schedule]: unknown key(s) foo"),
    ('[alarm_bridge.schedule]\nenabled = "yes"\n', "alarm_bridge.schedule.enabled"),
    ("[alarm_bridge.schedule]\nevery_hours = 0\n", "alarm_bridge.schedule.every_hours"),
    ("[alarm_bridge.schedule]\ngrace_hours = 0\n", "alarm_bridge.schedule.grace_hours"),
    ("[alarm_bridge.schedule]\nstreak = 0\n", "alarm_bridge.schedule.streak"),
    ('[alarm_bridge.schedule]\nskip = "acme/x"\n', "alarm_bridge.schedule.skip"),
    (SKIP + 'reasons = ["red"]\n', "alarm_bridge.schedule.skip[0].repo"),
    (SKIP + 'repo = "a/b"\nreasons = ["x"]\n', "alarm_bridge.schedule.skip[0].reasons"),
    (SKIP + 'repo = "a/b"\nreasons = []\n', "alarm_bridge.schedule.skip[0].reasons"),
    (SKIP + 'repo = "a/b"\nx = 1\n', "alarm_bridge.schedule.skip[0]: unknown key(s) x"),
    (JOB + 'workflow = "a.yml"\njob = "x"\n', "alarm_bridge.schedule.job[0].repo"),
    (JOB + 'repo = "a/b"\njob = "x"\n', "alarm_bridge.schedule.job[0].workflow"),
    (JOB + 'repo = "a/b"\nworkflow = "a.yml"\njob = " "\n', "alarm_bridge.schedule.job[0].job"),
])
def test_schedule_errors(home, write_config, extra, text):
    assert text in load_error(write_config, home, extra)


# --- [[alarm_bridge.probe]] -------------------------------------------------------------------------------------------

PROBE = ('[alarm_bridge]\n[[alarm_bridge.probe]]\nname = "svc"\nurl = "https://svc.example/health"\n'
         'reference_url = "https://ref.example/"\nagent = "agent-a"\n')


def test_probe_loads_with_defaults(home, write_config):
    assert load(write_config, home, PROBE).alarm_bridge["probes"] == [
        {"name": "svc", "url": "https://svc.example/health", "reference_url": "https://ref.example/", "agent": "agent-a",
         "equals": {}, "same": [], "rising": [], "after": 2}]


def test_probe_loads_its_rules(home, write_config):
    probe = load(write_config, home, PROBE + 'equals = { status = "ok", up = true }\n'
                                             'same = [["count", "alive"]]\nrising = ["since"]\nafter = 3\n').alarm_bridge["probes"][0]
    assert probe["equals"] == {"status": "ok", "up": True}
    assert probe["same"] == [["count", "alive"]]
    assert probe["rising"] == ["since"]
    assert probe["after"] == 3


@pytest.mark.parametrize("old, new, message", [
    ('name = "svc"\n', '', "alarm_bridge.probe[0].name"),
    ('name = "svc"\n', 'name = "a b"\n', "alarm_bridge.probe[0].name"),
    ('url = "https://svc.example/health"\n', 'url = "http://svc.example/health"\n', "alarm_bridge.probe[0].url"),
    ('url = "https://svc.example/health"\n', 'url = "https://name:word@localhost/health"\n', "alarm_bridge.probe[0].url"),
    ('url = "https://svc.example/health"\n', 'url = "https://svc.example/health?k=1"\n', "alarm_bridge.probe[0].url"),
    ('url = "https://svc.example/health"\n', '', "alarm_bridge.probe[0].url"),
    ('reference_url = "https://ref.example/"\n', '', "alarm_bridge.probe[0].reference_url"),
    ('agent = "agent-a"\n', 'agent = "a b"\n', "alarm_bridge.probe[0].agent"),
    ('agent = "agent-a"\n', 'agent = "agent-a"\nafter = 0\n', "alarm_bridge.probe[0].after"),
    ('agent = "agent-a"\n', 'agent = "agent-a"\nequals = { status = 1.5 }\n', "alarm_bridge.probe[0].equals"),
    ('agent = "agent-a"\n', 'agent = "agent-a"\nsame = [["count"]]\n', "alarm_bridge.probe[0].same"),
    ('agent = "agent-a"\n', 'agent = "agent-a"\nrising = "since"\n', "alarm_bridge.probe[0].rising"),
    ('agent = "agent-a"\n', 'agent = "agent-a"\nrising = ["a b"]\n', "alarm_bridge.probe[0].rising"),
    ('agent = "agent-a"\n', 'agent = "agent-a"\nfoo = 1\n', "alarm_bridge.probe[0]: unknown key(s) foo"),
])
def test_probe_errors(home, write_config, old, new, message):
    assert message in load_error(write_config, home, PROBE.replace(old, new))


def test_probe_names_are_unique(home, write_config):
    twice = PROBE + PROBE.replace("[alarm_bridge]\n", "")
    assert "alarm_bridge.probe[1].name: \"svc\" is already used" in load_error(write_config, home, twice)
