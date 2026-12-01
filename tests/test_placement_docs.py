# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The placement docs say what the code does (v0.63.0): the README section, the example config, the claim that nothing
but `hk start`, the autostart gate and `reconcile` places an agent, and the rule that a repository's own
`.herdr/config.toml` cannot pin a profile, name a pool or switch placement on."""
import re
import tomllib
from pathlib import Path

import pytest

from docs_text import manual
from herdr_kit import cli, config, layers, placement
from private_docs import changelog_entry, private_doc

ROOT = Path(__file__).resolve().parents[1]
README = manual()
EXAMPLE = ROOT / "docs" / "examples" / "work-and-private.toml"
LIB = ROOT / "lib" / "herdr_kit"


def section():
    """The `### Placement` subsection of the README: right after `### Profiles and pools`, before the migration section (a sibling, since 0.64.0)."""
    a = README.index("### Placement\n")
    return README[a:README.index("\n### ", a + 1)]


def flat(text):
    return " ".join(text.split())


# --- the README section -----------------------------------------------------------------------------------------

def test_readme_placement_section_sits_between_profiles_and_pools_and_hq():
    heads = [m.group(0) for m in re.finditer(r"^###? .*$", README, flags=re.M)]
    i = heads.index("### Placement")
    assert heads[i - 1] == "### Profiles and pools" and heads[i + 1] == "### Moving agents between sessions (`hk migrate`)"


def test_readme_placement_section_names_every_key_command_and_flag():
    text = flat(section())
    for need in ("[placement]", "`mode`", "`history_days`", "`project.profile`", "`project.pool`",
                 "hk start --profile", "hk placement show", "hk placement log", "--probe", "--all", "--json", "-n N",
                 "mode = \"off\"", "mode = \"report\"", "mode = \"act\"", "[switch] enabled", "min_headroom",
                 "target_max", "--session", "autostart", "hk compact install --release"):
        assert need in text, need
    # the spare rule, the rollout and the rollback, each as its own sentence
    assert re.search(r"keeps? one empty session spare.*unless it is the only candidate left", text)
    assert re.search(r"Rollout: install the release first.*`report`.*`hk placement log`.*then `mode = \"act\"`", text)
    assert re.search(r"Rollback: .*`hk compact install --release <previous>`.*older tag ignores `\[placement\]`, "
                     r"`project\.profile` and `project\.pool`.*start where `hk start` starts them today.*pins are lost", text)
    assert "rejects unknown keys" not in text and "refuses first" not in text     # an older release does not refuse them


def test_readme_placement_section_lists_the_six_rules_in_the_order_the_code_decides():
    rules = re.findall(r"^(\d)\. `?([^`\n]+?)`?[ :(]", section(), flags=re.M)
    assert [n for n, _ in rules] == ["1", "2", "3", "4", "5", "6"]
    labels = [placement.RULE_LABELS[r] for r in ("session", "profile", "pin", "history", "ranking", "default")]
    assert [re.sub(r"\s.*", "", w) for _, w in rules] == [re.sub(r"\s.*", "", w) for w in labels]


def test_readme_section_states_the_defaults_the_code_has():
    text = flat(section())
    assert config.PLACEMENT_DEFAULTS == {"mode": "report", "history_days": 30}
    assert 'mode = "report"' in text and "history_days = 30" in text
    assert "`min_headroom` (20)" in text and "`target_max` (95)" in text


def test_readme_section_names_every_log_action_and_doctor_row_of_the_code():
    text = section()
    actions = set()
    for f in LIB.glob("*.py"):
        actions |= set(re.findall(r'"(placement_[a-z_]+)"', f.read_text(encoding="utf-8")))
    assert {"placement_decision", "placement_default", "placement_refused", "placement_skipped",
            "placement_error"} <= actions
    for name in sorted(actions):
        if name in ("placement_no_usage", "placement_pool_ambiguous") or name.startswith("placement_"):
            assert f"`{name}`" in text, name
    for row in ("placement_no_usage", "placement_pool_ambiguous"):
        assert (LIB / "doctor.py").read_text(encoding="utf-8").count(f'id="{row}"') == 1 and f"`{row}`" in text


def test_readme_never_says_the_daemon_places():
    text = section()
    sentences = re.split(r"(?<=[.;])\s+", flat(text))
    said = [s for s in sentences if re.search(r"daemon", s)]
    assert said and all(re.search(r"\bnever\b|\bnothing\b|\bno\b|\bnot\b", s) for s in said), said
    assert re.search(r"The daemon, `hk handoff`, `hk restart`, `hk switch` and the pane actions \"Start agent here\" "
                     r"and \"New agent pane\" place nothing", flat(text))
    # ... and the code agrees: placement is reached from `hk start`, the `reconcile` gate and the commands only
    callers = {f.name for f in LIB.glob("*.py") if f.name != "placement.py"
               and re.search(r"import placement\b|from \. import [^\n]*\bplacement\b|\bplacement\.(?:decide|place|gate|"
                             r"read_world|record|show_rows|log_rows)\(", f.read_text(encoding="utf-8"))}
    assert callers == {"cli.py", "reconcile.py", "doctor.py"}, callers


# --- the example config -----------------------------------------------------------------------------------------

def test_example_config_has_a_profile_pin_and_loads(home):
    raw = tomllib.loads(EXAMPLE.read_text(encoding="utf-8"))
    assert raw["placement"] == {"mode": "report", "history_days": 30}
    assert [p["profile"] for p in raw["project"] if "profile" in p] == ["acme"]
    d = home / ".config" / "herdr-kit"
    d.mkdir(parents=True)
    (d / "config.toml").write_text(EXAMPLE.read_text(encoding="utf-8"))
    cfg = config.load(check_paths=False)
    assert cfg.placement == {"mode": "report", "history_days": 30}
    api = cfg.project("api")
    assert api.profile == "acme" and cfg.profile(api.profile).pool == "work" and api.placement_pool is None
    assert cfg.project("blog").profile is None
    from herdr_kit import doctor
    found = []
    doctor.placement_checks(cfg, lambda state, what, hint="", id=None, unlocks=None, **k: found.append(id))
    assert found == []                      # one profile in each pool: nothing to warn about


def test_public_docs_do_not_name_internal_paths():
    for name, text in (("the README section", section()), ("the example config", EXAMPLE.read_text(encoding="utf-8"))):
        assert "internal/" not in text, name


# --- a repository's own file ------------------------------------------------------------------------------------

PROJECT_FILE = 'profile = "acme"\npool = "work"\n[placement]\nmode = "act"\n'
CONFIG = """\
version = 2
{trust}
[[pool]]
name = "work"
[[profile]]
name = "acme"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "~/.claude-acme" }}
[[session]]
name = "work"
profile = "acme"
[[project]]
name = "api"
path = "~/code/api"
"""


@pytest.fixture
def repo(home, write_config, monkeypatch):
    monkeypatch.delenv("HERDR_KIT_MACHINE_CONFIG", raising=False)
    (home / "code" / "api" / ".herdr").mkdir(parents=True)
    (home / "code" / "api" / ".herdr" / "config.toml").write_text(PROJECT_FILE)

    def setup(trust=""):
        write_config(CONFIG.format(trust=trust))
        return next(s for s in layers.read(config.config_path(), config.machine_path(), config.SCHEMA_VERSION).projects
                    if s.name == "api")
    return setup


def test_a_project_file_cannot_pin_a_profile_name_a_pool_or_set_placement(repo, home):
    """`project.pool` and `project.profile` are class `permissions` (a repository's file may not set them) and
    `[placement]` is no project key at all: all three are ignored, before and after `hk trust`."""
    for step in ("untrusted", "trusted"):
        state = repo()
        if step == "trusted":
            cli.main(["trust", "api"])
            state = repo()
        cfg = config.load(check_paths=False)
        api = cfg.project("api")
        assert api.profile is None and api.placement_pool is None, step
        assert cfg.placement == {"mode": "report", "history_days": 30}, step
        ignored = dict(state.ignored)
        for key in ("profile", "pool"):
            assert f"project:{key}" in ignored and "not allowed at trust" in ignored[f"project:{key}"], (step, key)
        assert ignored["project:placement"] == "not a project-file key", step


def test_only_your_own_file_can_trust_a_folder_to_pin_and_even_then_placement_is_refused(repo, home):
    """The one way a repository's `pool` or `profile` applies is an entry of your own file that trusts that folder at
    level `full` (and `hk trust` for the exact content); `[placement]` stays ignored at every level."""
    state = repo('[[trust.source]]\npath = "~/code/api"\nlevel = "full"\n')
    cli.main(["trust", "api"])
    state = repo('[[trust.source]]\npath = "~/code/api"\nlevel = "full"\n')
    cfg = config.load(check_paths=False)
    api = cfg.project("api")
    assert (api.profile, api.placement_pool) == ("acme", "work")
    assert cfg.placement["mode"] == "report"
    assert dict(state.ignored)["project:placement"] == "not a project-file key"


# --- wording that the code backs ----------------------------------------------------------------------------------

def test_readme_section_wording_matches_the_code():
    text = flat(section())
    assert re.search(r"`mode = \"off\"`: plain `hk start` and autostart run no placement", text)       # a flag still reads
    assert re.search(r"1\. `--session S`: S\. Only the pool wall is checked: a session that does not list the project is not refused", text)
    assert re.search(r"2\. `--profile X`: .*project's pool; when the project's pool is ambiguous .*any profile with a session "
                     r"that may run the project is accepted", text)
    assert "ASCII letter or digit" in text and placement._encoded("é-ü1") == "---1"
    assert re.search(r"`hk placement show`.*It writes nothing except the figure that `--probe` measures", text)
    assert re.search(r"fewer than two sessions.*exit 1.*has no session that runs", text)


def test_the_spec_says_what_the_code_does_about_rollback_and_the_handoff_copy():
    spec = flat(private_doc("specs/2026-11-29-placement-design.md"))
    rollback = spec[spec.index("- Rollback:"):spec.index("## Tasks")]
    assert "rejects unknown keys" not in rollback and "refuses with that release" not in rollback
    assert "ignores" in rollback and "pins are lost" in rollback
    assert "the copy in B is the newer one" not in spec
    assert re.search(r"the copy keeps the transcript's mtime.*tie.*config order.*already runs", spec)


# --- the two sentences of the 0.63.0 review carry-over ------------------------------------------------------------

def test_readme_autostart_sentence_names_the_reads_and_the_row():
    a = README.index("**Autostart.**")
    text = flat(README[a:README.index("\n**", a + 3)])
    assert "In `report` and `off` autostart is unchanged" not in text
    assert re.search(r"In `off` autostart reads and writes nothing; in `report` it starts what it started before\. For a "
                     r"project listed in two or more sessions the gate also reads Herdr's session and agent lists, and writes "
                     r"a row for a project it decides something about \(`placement_decision`, `placement_default` when no "
                     r"figure decided it, or `placement_refused`; none when the project already runs, is listed in one "
                     r"session only, or in a dry run, which takes no lock and writes no row\); the gate runs under the "
                     r"session's lock\.", text)


def test_no_doc_says_the_pane_actions_place_nothing_without_naming_the_two_that_do_not():
    """"Sync workspaces" is a pane action that reconciles and so reaches the gate: only "Start agent here" and
    "New agent pane" place nothing."""
    entry = flat(changelog_entry((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), "## 0.63.0"))
    for name, text in (("README", flat(README)), ("CHANGELOG 0.63.0", entry)):
        assert "pane actions place nothing" not in text, name
        assert 'the pane actions "Start agent here" and "New agent pane" place nothing' in text, name


def test_changelog_0_63_0_does_not_call_the_keys_all_additive():
    entry = flat(changelog_entry((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), "## 0.63.0"))
    assert "- Keys (" in entry                                        # positive control: the bullet is found
    assert "all additive" not in entry
    assert ("Keys (no existing key changed; an older tag ignores all three, checked by loading such a config with the "
            "v0.62.2 loader)") in entry
    assert "(a config that names a missing profile or pool does not load in 0.63.0 and later)" in entry


def test_a_config_naming_a_missing_profile_does_not_load(home, write_config):
    """What the changelog sentence above says is true of the loader."""
    write_config(f'[[profile]]\nname = "p1"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/.c" }}\n[[session]]\nname = "sa"\n'
                 f'profile = "p1"\n[[project]]\nname = "app"\npath = "{home}"\nprofile = "missing"\n')
    with pytest.raises(config.ConfigError, match="missing"):
        config.load(check_paths=False)
