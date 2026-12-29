# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The providers docs say what the code does (v0.65.0): the README section, the command and key tables, the example
config, the CHANGELOG entry and the spec as amended to what was built.

What the README says about tiers is read back from the adapters, the doctor rows it names are the ones `doctor.py` has,
the sentence about Codex reads follows `providers.codex.FORMAT`, and the example is loaded by the real loader."""
import json
import re
from pathlib import Path

from herdr_kit import cli, config, keys, providers
from herdr_kit.providers import codex
from docs_text import body, manual
from release_docs import changelog_entry, private_doc

ROOT = Path(__file__).resolve().parents[1]
README = manual()
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
EXAMPLE_PATH = ROOT / "docs" / "examples" / "codex-profile.toml"
EXAMPLE = EXAMPLE_PATH.read_text(encoding="utf-8")
HEADING = "### Providers"
LIB = ROOT / "lib" / "herdr_kit"
MEASURED = ROOT / "tests" / "fixtures" / "codex_measured.json"


def spec():
    """The design spec: a private document, so a test that reads it skips in the exported tree."""
    return private_doc("specs/2026-11-29-providers-design.md")


def plan():
    """The implementation plan: a private document, so a test that reads it skips in the exported tree."""
    return private_doc("plans/2026-11-29-providers-0650.md")


# What `hk` knew at v0.64.0: every top-level command (the parser's) and, in tests/fixtures/keys_0_64_0.json, every
# pattern of the key registry. This release adds neither a command nor a key beyond `profile.providers`.
COMMANDS_0_64_0 = [
    "_click", "_hook", "_post-update", "activate", "add", "agents", "audit", "ci", "compact", "config", "context", "crons",
    "doctor", "down", "focus", "handoff", "improve", "inbox", "init", "lanes", "map", "migrate", "models", "msg-policy",
    "open", "placement", "plugins", "pool", "priorities", "process", "profile", "projects", "quality", "release", "remove",
    "restart", "restart-precheck", "review", "rules", "shell-init", "spawn-policy", "start", "status", "switch", "trust",
    "uninstall", "untrust", "up", "update", "usage", "version", "watch"]
KEYS_0_64_0 = ROOT / "tests" / "fixtures" / "keys_0_64_0.json"


def flat(text):
    return " ".join(text.split())


def plain(text):
    """Flat, lower case, no backticks: for sentences whose wording matters and whose markup does not."""
    return flat(text).replace("`", "").lower()


def section():
    """The README section: a sibling `###` right after the migration section, before "HQ coordinator"."""
    a = README.index(HEADING + "\n")
    return README[a:README.index("\n### ", a + 1)]


def entry(heading="## 0.65.0"):
    return changelog_entry(CHANGELOG, heading)


def bullet(text, start):
    """The bullet of a changelog entry that starts with `start`, up to the next bullet."""
    a = text.index(start)
    m = re.search(r"\n- ", text[a + 2:])
    return text[a:a + 2 + m.start()] if m else text[a:]


def doctor_rows():
    src = (LIB / "doctor.py").read_text(encoding="utf-8")
    return sorted(set(re.findall(r'id=f?"(provider_[a-z_]+|profile_env_credential|model_unmapped)', src)))


# --- the README names what exists -----------------------------------------------------------------------------------

def test_the_section_sits_between_the_migration_section_and_hq_coordinator():
    a, b, c = (README.index(h) for h in ("### Moving agents between sessions (`hk migrate`)", HEADING + "\n",
                                          "### HQ coordinator"))
    assert a < b < c
    assert "\n### " not in README[a + 10:b].replace("\n### Providers", "")          # nothing else between the two


def test_readme_names_every_key_row_and_tier():
    text = flat(section()).replace("**", "")
    low = plain(section())
    for need in ("providers", "`claude`", "`codex`", "`gemini`", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "GEMINI_CLI_HOME",
                 "[pinned: tier 1]", "hk profile show", "hk usage", "hk context", "hk models", "hk status", "hk map"):
        assert need in text, need
    for need in ("tier 1", "tier 2", "tier 3", "detection is by data", "credentials never go in env",
                 "`-m`".replace("`", ""), "[defaults] model and effort are claude's", "rollout, in this order",
                 "rollback, in this order"):
        assert need in low, need
    # tiers: the table of the README is the adapters' own
    for kind in ("claude", "codex", "gemini"):
        assert re.search(rf"\| {kind} \| {providers.tier_of(kind)} \|", section()), kind
    assert providers.tier_of("claude") == 3 and providers.tier_of("codex") == 1       # positive control: the code is read
    assert providers.tier_of("opencode") == 1                                          # a kind with no adapter
    assert "is tier 1 with no adapter of its own" in text
    # the doctor rows: every row the code has is named, and the one the Codex reads bring is named as theirs
    rows = doctor_rows()
    assert {"provider_missing_home", "provider_cli_missing", "provider_shared_home", "profile_env_credential",
            "model_unmapped"} <= set(rows)
    for row in rows:
        assert f"`{row}`" in text, row
    assert "`provider_format`" in text
    if codex.FORMAT is None:
        assert "provider_format" not in rows              # no read, no row: the README says it comes with the reads
        assert re.search(r"`provider_format`[^.]*(arrives|comes) with the Codex reads", text)
    else:
        assert "provider_format" in rows
    assert re.search(r"Rollout, in this order: 1\. .*install the release.*2\. .*`providers`.*3\. .*`hk profile show", text)
    assert re.search(r"Rollback, in this order: 1\. edit the config by hand: remove `providers` from every `\[\[profile\]\]`.*"
                     r"2\. `hk compact install --release v0\.64\.1`", text)


def test_the_rollback_claims_are_the_ones_measured_against_v0_64_0():
    """What the real v0.64.0 code does with the new keys, measured by running it (the rollback proof of the release): it
    ignores the `providers` key itself (no error, no warning), rejects the `model` of a Codex or Gemini project with its Claude-name
    error, and reads a Codex-only profile as a Claude profile on the default config dir."""
    text = plain(section())
    assert "v0.64.0 ignores the providers key itself (no error, no warning)" in text
    assert "is also the config dir of profile 'main'" in text
    assert "unknown profile 'codex-only'" in text
    assert "rejects the model of a codex or gemini project that is not a claude name, in a project or in models" in text
    assert "use opus, sonnet, haiku, fable or a full id starting with claude-" in text
    assert "a codex-only profile is read again as a claude profile on the default ~/.claude" in text


MARKER_SET = "Codex context, usage and live model are read from its rollouts"
MARKER_NONE = "Codex reads are not in this release: the format was not measured"


def sentence_for(fmt, measured_path):
    """The one sentence the README must carry for a value of `FORMAT`: set, the reads and the CLI they were measured on;
    None, that they are not in the release."""
    if fmt is None:
        return MARKER_NONE
    version = json.loads(Path(measured_path).read_text(encoding="utf-8"))["cli_version"]
    return f"{MARKER_SET} (measured on CLI {version})"


def test_readme_says_what_codex_reads_follow_the_format_constant():
    text = flat(section())
    assert sentence_for(codex.FORMAT, MEASURED) in text
    # the other sentence is not there in any wording: a README that carries the wrong one fails
    assert (MARKER_SET not in text) if codex.FORMAT is None else (MARKER_NONE not in text)
    assert ("Codex reads are not in this release" in text) is (codex.FORMAT is None)       # positive control: the constant is read


def test_the_sentence_chooser_picks_by_the_constant(tmp_path):
    """Mutation guard of the test above: a set format asks for the measured version, a missing one never reads the file."""
    measured = tmp_path / "codex_measured.json"
    measured.write_text(json.dumps({"cli_version": "1.2.3"}))
    assert sentence_for(None, tmp_path / "absent.json").startswith("Codex reads are not in this release")
    assert sentence_for({"any": 1}, measured) == ("Codex context, usage and live model are read from its rollouts "
                                                   "(measured on CLI 1.2.3)")
    assert sentence_for(None, measured) != sentence_for({"any": 1}, measured)


def test_readme_says_a_provider_list_restricts_only_when_written():
    text = flat(section()).replace("**", "")
    assert "Without a `providers` list every kind may run, as before; only a written list refuses" in text


def test_the_command_table_names_the_provider_lines_of_profile_show():
    row = next(line for line in README.splitlines() if line.startswith("| `hk profile list [--json]`"))
    assert "one `provider` line per Codex or Gemini provider" in row
    assert "`[[profile]] providers`" in row


def test_the_migration_section_still_says_a_non_claude_agent_is_pinned():
    migrate = README[README.index("### Moving agents between sessions (`hk migrate`)"):README.index(HEADING + "\n")]
    assert "A non-Claude agent is pinned" in flat(migrate)
    assert "(providers, a later release)" not in flat(migrate)          # it was this release: say what holds now
    assert flat(migrate).count("it has no state-file move yet, see Providers)") == 2          # both places say so


def test_the_key_table_in_the_readme_is_generated():
    m = re.search(r"<!-- keys:begin.*?-->\n(.*?)\n<!-- keys:end -->", body("trust-levels.md"), re.S)
    assert m and m.group(1) == keys.table(markdown=True), "regenerate it: hk config keys --markdown"
    assert "| `profile.providers` |" in m.group(1)


# --- the example ------------------------------------------------------------------------------------------------------

def test_the_example_loads_and_is_a_codex_profile(home, write_config):
    write_config(EXAMPLE)
    cfg = config.load(check_paths=False)
    work, codex_only = cfg.profile("work"), cfg.profile("codex-only")
    assert work.providers == ("claude", "codex") and work.kinds == ("claude", "codex")
    assert {"CLAUDE_CONFIG_DIR", "CODEX_HOME"} <= set(work.env)
    assert codex_only.providers == ("codex",) and codex_only.kinds == ("codex",) and "CLAUDE_CONFIG_DIR" not in codex_only.env
    proj = next(p for p in cfg.projects if p.agent == "codex")
    assert proj.model_default[0] and not proj.model_default[0].startswith("claude")
    assert "credentials never go in env" in plain(EXAMPLE)
    assert providers.configured(cfg)                                     # positive control: the example turns the views on


def test_the_example_holds_no_secret_and_no_credential_key():
    keys_named = re.findall(r"^\s*([A-Za-z_]+)\s*=", EXAMPLE, re.M)
    assert not any(re.search(r"TOKEN|SECRET|PASSWORD|APIKEY|_KEY$", k, re.I) for k in keys_named)


# --- this release adds no command and no other key ---------------------------------------------------------------------

def test_this_release_adds_no_command_and_no_other_key():
    parser = cli.build_parser()
    sub = next(a for a in parser._actions if a.__class__.__name__ == "_SubParsersAction")
    assert sorted(sub.choices) == sorted([*COMMANDS_0_64_0, "repo-hygiene", "alarms"])   # the second: repo hygiene; 0.71.0
    old = set(json.loads(KEYS_0_64_0.read_text(encoding="utf-8")))
    now = {k.pattern for k in keys.REGISTRY}
    assert old <= now and now - old == {"profile.providers", "features.migrate_same_profile",    # the second: 0.66.2
                                        "lanes.lock_dir", "lanes.held_env", "lanes.owner_env",      # these: 0.67.0
                                        "lanes.priority_prefixes", "lanes.priority_yield_max_min",
                                        "lanes.light_slots", "lanes.light_held_env",                 # these: 0.68.0
                                        "lanes.heavy_patterns",      # this one: 0.74.0
                                        "idle_watch.pr_authors",     # this one: 0.75.0
                                        "features.input_guard"} | {                                  # 0.70.3
        k for k in now if k.split(".")[0] in ("repo_hygiene", "alarm_bridge", "hook_watch")} | {  # the last: 0.72.0
        k for k in now if k.startswith(("lanes.gates", "lanes.headroom.", "lanes.pressure."))}    # gates: 0.75.0
    assert len(old) > 100                                                 # positive control: the fixture is the registry


# --- the CHANGELOG ---------------------------------------------------------------------------------------------------

def test_changelog_0_65_0_known_limits_bullet_is_word_for_word_0_64_0s():
    """The cross-wall table did not change, so its Known limits did not either (the new limits are a bullet of their own)."""
    new = bullet(entry("## 0.65.0"), "- Known limits:")
    old = bullet(entry("## 0.64.0"), "- Known limits:")
    assert new == old and len(new) > 1500                                  # positive control: a real bullet, not an empty match
    assert "- Provider limits:" in entry("## 0.65.0")


def test_the_deliberate_changes_are_listed_in_the_changelog():
    log = flat(entry("## 0.65.0"))
    assert "Deliberate changes of existing behaviour" in log
    for need in ("`hk handoff`", "pinned", "`left` row", "stops with its session",                    # change 1
                 "on a Codex or Gemini project is valid and becomes `-m`",                               # change 2
                 "`hk profile show` provider lines", "the `provider` column and key",                          # change 3
                 "[pinned: tier 1]"):
        assert need in log, need
    # the unknown kind (`?`) is still a refusal, as in 0.64.0 (HQ veto V2); a busy pinned agent refuses a manual handoff (V1)
    assert re.search(r'agent Herdr names no kind for \(`\?`\) is still a refusal, as in 0.64\.0', log)
    # corrected in 0.66.0: background work is read from a Claude transcript, so it is not a refusal for a pinned agent
    assert "refuses while a pinned agent works or is held" in log
    assert "background work is read for Claude agents only" in log
    assert "refuses while a pinned agent works, is held or has background work" not in log


def test_the_changelog_names_each_area_and_the_class():
    log = flat(entry("## 0.65.0"))
    low = plain(entry("## 0.65.0"))
    for need in ("adapter", "providers", "model and effort", "pinned agents", "views and marks", "placement by provider",
                 "provider_missing_home", "provider_cli_missing", "provider_shared_home", "profile_env_credential",
                 "model_unmapped", "codex reads: not in this release", "deferred", "operating-condition", "rollback",
                 "v0.64.1", "no new file"):
        assert need in low, need
    claim = "Codex context, usage and live model are read from its rollouts"
    if codex.FORMAT is None:
        assert claim not in log                  # no measured format: the changelog does not say the reads exist
    else:
        assert claim in log                      # a measured format: it says so
    assert "`hk profile show`" in log
    assert "no new command" in plain(log)


def test_known_limits_and_deferred_are_the_table_of_the_plan():
    text = flat(section())
    # the README is the 0.66.0 text: the 0.65.0 promise "planned for 0.66.0 once measured" became "needs a measurement on a
    # logged-in Codex (not available)" (tests/test_providers0660_docs.py pins the wording)
    for need in ("Codex agents are pinned", "not in this release (the format was not measured); they need a measurement on a "
                 "logged-in Codex (not available)", "Gemini agent has `run` and `-m` only", "no model guard",
                 "`[compact] providers`", "0.67.0", "0.68.0", "`hk profile add --providers`"):
        assert need in text, need
    log = flat(bullet(entry("## 0.65.0"), "- Provider limits:"))
    assert "not in this release (the format was not measured); planned for 0.66.0 once measured" in log
    assert re.search(r"Deferred: ", flat(entry("## 0.65.0")))


# --- the spec as amended -----------------------------------------------------------------------------------------------

def test_the_spec_carries_the_rulings_of_the_plan_and_the_conflicts_resolved():
    text = spec()
    flat_spec = flat(text)
    assert "## Rulings of this plan" in text
    assert "## Conflicts with the spec: resolution" in text
    after = flat(text[text.index("## Rulings of this plan"):])
    for need in ("Codex is tier 1 in v0.65.0", "`statefile` only in 0.66.0", "Confirmed in review",                  # Ruling 3
                 "restricts only when written", "an absent list refuses nothing",                          # Ruling 4
                 "snapshots on demand", "goldens from v0.64.0", "`history` returns the newest mtime",
                 "`launch` and `-m` are not gated by the spike"):
        assert need in after, need
    assert "Rulings of the plan win over the text above" in flat_spec
    for first, last in (("3. **Codex is tier 1", "4. **"), ("4. **`providers` restricts", "5. **")):      # both rulings
        assert "Confirmed in review" in after[after.index(first):after.index(last, after.index(first))], first


def test_the_plan_names_only_golden_tests_that_exist():
    golden = (ROOT / "tests" / "test_providers_golden.py").read_text(encoding="utf-8")
    have = set(re.findall(r"^def (test_\w+)", golden, re.M))
    text = plan()
    table = text[text.index("| Site (cda48ef)"):]
    table = table[:table.index("\n\n")]
    named = set(re.findall(r"`(test_\w+)", table))
    assert len(named) > 15 and named & have                                  # positive control: the table is read
    assert named <= have, sorted(named - have)


# --- public docs -------------------------------------------------------------------------------------------------------

def public_texts():
    """The text this release adds or amends (the README Development section names the `internal` folder on purpose, so
    the whole README is not scanned)."""
    return {"README section": section(), "CHANGELOG 0.65.0": entry("## 0.65.0"), "example": EXAMPLE}


def test_public_docs_do_not_name_internal_paths():
    pattern = re.compile(r"(^|[\s`(\"'/])internal/")
    for name, text in public_texts().items():
        assert not pattern.search(text), name
    assert pattern.search("see internal/notes.md")                           # positive control: the pattern matches


def test_the_spec_does_not_name_internal_paths():
    pattern = re.compile(r"(^|[\s`(\"'/])internal/")
    assert not pattern.search(spec())
    assert pattern.search("see internal/notes.md")                           # positive control: the pattern matches


# --- what the docs claim for an install with no configured provider -------------------------------------------------------

def test_the_docs_do_not_say_an_unconfigured_install_is_unchanged_but_name_what_reaches_every_agent(home, write_config):
    """A project with `agent = "codex"` on the default home is not "configured", yet the pinned handoff row, the valid `model`
    and two doctor texts reach it: the docs say a Claude-only install is unchanged and list those for every Codex or Gemini agent."""
    readme, log = flat(section()).replace("**", ""), flat(entry("## 0.65.0"))
    for text in (readme, log):
        assert "An install with no Codex or Gemini configured prints and does what" not in text
        assert "installs with no" not in text
    assert "A Claude-only install prints and does what 0.64.0 did" in readme
    assert "A Claude-only install prints and does what 0.64.1 did" in log
    assert "Three things reach every Codex or Gemini agent, configured or not" in readme
    assert "behaves as 0.64.0" not in readme
    for need in ("runs codex: pinned (stops with its session)", "runs codex, and hk handoff moves Claude agents",
                 "appears only once a provider is configured", "warns only once a provider is configured"):
        assert need in readme or need in log, need
    assert "4. `hk doctor`, for any Codex or Gemini project, configured or not" in log
    # and they are the code's: a bare `agent = "codex"` project is not a configured provider, yet its `model` loads and the
    # doctor words its gap as pinned
    write_config('''version = 1
[[profile]]
name = "one"
env = { CLAUDE_CONFIG_DIR = "~/.claude-one" }
[[profile]]
name = "two"
env = { CLAUDE_CONFIG_DIR = "~/.claude-two" }
[[session]]
name = "s1"
profile = "one"
[[session]]
name = "s2"
profile = "two"
[[project]]
name = "cx"
path = "~/code/cx"
agent = "codex"
model = "gpt-5"
''')
    cfg = config.load(check_paths=False)
    assert not providers.configured(cfg) and cfg.project("cx").model_default == ("gpt-5", None)
    from herdr_kit import doctor
    assert any("runs codex: pinned (stops with its session)" in g[3] for g in doctor.pool_candidate_gaps(cfg))


def test_the_spec_no_longer_says_an_older_release_rejects_unknown_keys():
    text = flat(spec()).replace("**", "")
    assert "an older release rejects unknown keys" not in text
    assert "ignores the `profile.providers` key itself (no error, no warning)" in text
    assert "rejects a non-Claude `model`/`models` that is not a Claude name with its Claude-name error" in text
