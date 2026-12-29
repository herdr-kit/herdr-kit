# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The 0.66.0 docs say what the code does: the README section and its `[compact]` example, the CHANGELOG entry (the key, what
is deferred and why, the known limits, the rollback), the example config, and the spec as amended (the measured `codex resume
--help` form, the rulings of the plan, what is not decided).

What the docs promise for Codex is read back from the code: the sentence "needs a measurement on a logged-in Codex (not
available)" is the adapter's own `NEEDS_MEASUREMENT`, the doctor rows named are the ones the adapters explain, and the
example is loaded by the real loader."""
import json
import re
from pathlib import Path

from herdr_kit import cli, config, keys, providers
from herdr_kit.providers import codex

from docs_text import manual
from release_docs import changelog_entry, private_doc
from test_providers_docs import COMMANDS_0_64_0

ROOT = Path(__file__).resolve().parents[1]
README = manual()
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
EXAMPLE = (ROOT / "docs" / "examples" / "codex-profile.toml").read_text(encoding="utf-8")
HEADING = "### Providers"
WAIT = "needs a measurement on a logged-in Codex (not available)"
KEYS_0_64_0 = ROOT / "tests" / "fixtures" / "keys_0_64_0.json"


def spec():
    """The design document (private repository only: a test that reads it skips in an exported tree)."""
    return private_doc("specs/2026-11-29-providers-design.md")


def flat(text):
    return " ".join(text.split())


def plain(text):
    return flat(text).replace("`", "").replace("**", "").lower()


def section():
    a = README.index(HEADING + "\n")
    return README[a:README.index("\n### ", a + 1)]


def entry(heading="## 0.66.0"):
    return changelog_entry(CHANGELOG, heading)


def bullet(text, start):
    a = text.index(start)
    m = re.search(r"\n- ", text[a + 2:])
    return text[a:a + 2 + m.start()] if m else text[a:]


def compact_example():
    """The `[compact]` TOML block of the README that carries `[[compact.rule]]` (the one under "Compact")."""
    a = README.index("```toml\n[compact]\nenabled = true\ndry_run = true")
    return README[a:README.index("```\n", a + 10)]


# --- the README -----------------------------------------------------------------------------------------------------

def test_readme_names_the_key_the_rule_filter_and_the_gate():
    text = plain(section())
    for need in ("[compact] providers", 'default ["claude"]', "claude is always on, listed or not",
                 "a [[compact.rule]] without providers is for claude only",
                 "listed in [compact] providers and declared by its adapter",
                 "no effect on a claude-only install",
                 "hk restart <name> --dry-run prints the plan and the launch line",
                 "needs --session", "provider_inert:<kind>:<capability>", "provider_inert:<kind>:path",
                 "the daemon runs no switch pass per provider"):
        assert need in text, need
    # the gate the text names is the code's: listed and declared; Codex declares `run` only
    assert "acts" in dir(providers) and "enabled" in dir(providers)
    assert codex.CodexAdapter.declared == frozenset({"run"})
    # the `[compact]` example of the README: the key (global, with the one-line way to turn Codex on) and the rule filter
    example = compact_example()
    head, rule = example.split("[[compact.rule]]")
    assert re.search(r'^# providers = \["claude"\]', head, re.M)
    assert '"codex"' in head.split("# providers", 1)[1]
    assert re.search(r'^# providers = \["claude"\]', rule, re.M) and "for Claude only" in rule
    assert example.count("# providers = [") == 2                                    # positive control: one key, one filter


def test_readme_says_codex_stays_pinned_and_what_needs_a_measurement():
    text = flat(section()).replace("**", "")
    assert codex.NEEDS_MEASUREMENT == WAIT                                         # the sentence is the adapter's own
    assert codex.FORMAT is None and codex.declared_for(codex.FORMAT) == frozenset({"run"})
    for what in ("compaction", "the state-file move", "rollout reads", "the restart run", "an effort key"):
        assert re.search(rf"{what}: {re.escape(WAIT)}", text), what
    low = plain(section())
    assert "codex stays pinned" in low and "no effort key" in low
    # none of these says it works
    for claim in ("codex agents are compacted", "codex agents are restarted", "a codex agent moves", "reads codex rollouts"):
        assert claim not in low, claim
    # the promise is reworded, not kept as a date, and no stale 0.66.0 promise is left
    for stale in ("planned for 0.66.0", "comes in 0.66.0", "that is 0.66.0 for Codex", "The state-file move is 0.66.0"):
        assert stale not in text, stale
    assert "planned for 0.67.0" in text                                            # positive control: 0.67.0 dates are kept


def test_the_background_work_claim_is_corrected_in_readme_and_changelog():
    """A manual `hk handoff` refuses while a pinned agent works or is held; background work is read for Claude agents only
    (a pinned agent has no transcript to read)."""
    claim = "refuses while a pinned agent works or is held"
    for name, text in (("README", flat(section())), ("CHANGELOG 0.65.0", flat(entry("## 0.65.0"))),
                       ("CHANGELOG 0.66.0", flat(entry()))):
        assert claim in text, name
        assert "background work is read for Claude agents only" in text, name
        assert "refuses while a pinned agent works, is held or has background work" not in text, name
        assert "works, is held or has background work (it would be cut)" not in text, name
    # the sentence is the code's: a pinned agent's row has no config dir, so `handoff.conditions` reads no transcript
    src = (ROOT / "lib" / "herdr_kit" / "handoff.py").read_text(encoding="utf-8")
    assert 'if r.get("cdir"):' in src.split("def conditions")[1].split("def live")[0]


def test_the_readme_deferred_line_names_the_wait_and_no_longer_lists_the_key():
    text = flat(section())
    tail = text[text.rindex("Deferred:"):]
    for need in ("Codex compact", "the run of `hk restart`", "the state-file move", "rollout reads", "the effort key",
                 "the threshold clamp", WAIT, "Gemini tier 2", "0.67.0", "`[[pool]] cross_provider`", "0.68.0",
                 "`hk profile add --providers`"):
        assert need in tail, need
    assert "`[compact] providers`" not in tail                                       # shipped: it is no longer deferred


def test_readme_rollback_of_0_66_0_names_the_order():
    text = flat(section()).replace("**", "")
    m = re.search(r"Rollback of 0\.66\.0, in this order: (.*?)(?= Known limits|$)", text)
    assert m, "the README names the 0.66.0 rollback"
    body = m.group(1)
    assert body.index("remove `[compact] providers`") < body.index("hk compact install --release v0.65.0")
    assert "`providers` of a `[[compact.rule]]`" in body and "no data to undo" in body
    assert "unknown key(s) providers" in body and "unknown or global-only key(s) providers" in body


# --- the CHANGELOG --------------------------------------------------------------------------------------------------

def test_changelog_0_66_0_has_known_limits_deferred_class_and_rollback():
    log = flat(entry())
    assert CHANGELOG.index("## 0.66.0\n") < CHANGELOG.index("## 0.65.0\n")             # newest first
    for need in ("`[compact] providers`", "`[[compact.rule]] providers`", "`providers.acts`", "`hk restart <name> --dry-run`",
                 "strict READY reader", "`Adapter.answers`", "`hk switch` per provider, **decision functions only**",
                 "`provider_inert:<kind>:<capability>`", "`provider_inert:<kind>:path`", "`provider_inert:gemini:statefile`",
                 "planned for 0.67.0", "`handoff.prepare` -> `handoff.notice_generic` alias exists in `providers.notice` and has "
                 "no call site yet", "`strict_ready` requires the per-kind fields", "Class: operating-condition",
                 "Deliberate changes of existing behaviour", "`--env` values are hidden", "a model cannot start with `-`",
                 "`model_unmapped` advice"):
        assert need in log, need
    # what a listed Codex changes for a name shared by a Claude and a Codex agent
    assert "`N agents named 'x'; add --session` (0.65.0 restarted the Claude one)" in log
    # Gemini has one row, Codex three
    assert "Codex: three rows" in log and "Gemini: one row" in log
    # known limits of this release: Codex stays pinned, each waits; no daemon pass; migrate; the TOCTOU
    limits = flat(bullet(entry(), "- Provider limits:"))
    assert limits.count(WAIT) >= 5, limits.count(WAIT)
    for need in ("Codex stays pinned", "no compact", "no restart run", "no state-file move", "no rollout reads", "no effort key",
                 "has no effect on a Claude install", "the daemon runs no switch pass per provider",
                 "`hk migrate` still pins Codex", "the TOCTOU between the re-check and `down <from>` remains"):
        assert need in limits, need
    # deferred: the table of the plan, the 0.67.0 and 0.68.0 items, the flag
    deferred = flat(bullet(entry(), "- Deferred:"))
    for need in ("second spike", "threshold clamp", "Codex reads", "the run of `hk restart` for Codex", "the effort `-c` key",
                 "`provider_format`", WAIT, "Gemini tier 2", "generic handoff move", "0.67.0", "`[[pool]] cross_provider`",
                 "0.68.0", "`hk profile add --providers`"):
        assert need in deferred, need
    # the rollback: the key and the rule filter first, then the release; v0.65.0 rejects both; no data to undo
    roll = flat(bullet(entry(), "- Rollback note:"))
    assert roll.index("remove `[compact] providers` and any `providers` of a `[[compact.rule]]`") < \
        roll.index("hk compact install --release v0.65.0")
    assert "unknown key(s) providers" in roll and "unknown or global-only key(s) providers" in roll
    assert "no data to undo" in roll


def test_known_limits_cover_the_cross_wall_table_and_no_new_command():
    """No new command exists, so the Known limits bullet of the cross-wall table is word for word the 0.65.0 one (which is
    word for word the 0.64.0 one), and the command set and the key registry are the ones of 0.65.0."""
    new, old = bullet(entry(), "- Known limits:"), bullet(entry("## 0.65.0"), "- Known limits:")
    assert new == old and len(new) > 1500                                              # positive control: a real bullet
    assert "No new command." in flat(entry())
    parser = cli.build_parser()
    sub = next(a for a in parser._actions if a.__class__.__name__ == "_SubParsersAction")
    assert sorted(sub.choices) == sorted([*COMMANDS_0_64_0, "repo-hygiene", "alarms"])   # 0.69.0 adds repo-hygiene, 0.71.0 alarms
    assert "`hk profile add --providers`" in flat(entry())                            # the flag is deferred, not added
    # the registry gains no pattern: `compact` is classed as a whole, so the two new keys are the class of their parents
    old_keys = set(json.loads(KEYS_0_64_0.read_text(encoding="utf-8")))
    new_keys = {k.pattern for k in keys.REGISTRY
                if k.pattern.split(".")[0] not in ("repo_hygiene", "alarm_bridge", "hook_watch")    # own tests
                and not k.pattern.startswith(("lanes.gates", "lanes.headroom.", "lanes.pressure."))}  # 0.75.0, own tests
    assert new_keys - old_keys == {"profile.providers", "features.migrate_same_profile",
                                                                      "lanes.lock_dir", "lanes.held_env", "lanes.owner_env",
                                                                          "lanes.priority_prefixes", "lanes.priority_yield_max_min",
                                                                          "lanes.light_slots", "lanes.light_held_env",
                                                                          "lanes.heavy_patterns",      # this one: 0.74.0
                                                                          "idle_watch.pr_authors",     # this one: 0.75.0
                                                                          "features.input_guard"}   # 0.66.2, 0.67.0, 0.68.0, 0.70.3
    assert keys.classify("compact.providers") == keys.classify("compact.restart_precheck_required")
    assert keys.classify("compact.rule.providers") == keys.classify("compact.rule.dry_run")
    assert keys.classify("compact.providers")[0] != keys.classify("profile.providers")[0]       # control: classes differ


def test_the_doctor_rows_the_docs_name_are_what_the_adapters_explain():
    for text in (flat(section()), flat(entry())):
        assert "provider_inert" in text
    assert sorted(providers.get("gemini").off_reasons) == ["statefile"]                # Gemini: one row
    assert sorted(providers.get("codex").off_reasons) == ["compact", "resume", "statefile"]       # Codex: three
    assert "planned for 0.67.0" in providers.get("gemini").off_reasons["statefile"]
    assert all(why == WAIT for why in providers.get("codex").off_reasons.values())


# --- the example ----------------------------------------------------------------------------------------------------

def test_the_example_loads(home, write_config):
    assert re.search(r'^# \[compact\]\n# providers = \["claude", "codex"\]$', EXAMPLE, re.M), "the commented block"
    assert WAIT in EXAMPLE and "restart of Codex agents comes in 0.66.0" not in EXAMPLE
    write_config(EXAMPLE)                                                            # the block is a comment: the default
    assert config.load(check_paths=False).compact["providers"] == ["claude"]
    # uncommented, the block loads and turns the key on (positive control: the text is real TOML for the real loader)
    block = re.search(r"^# (\[compact\]\n# providers = .*)$", EXAMPLE, re.M).group(1)
    live = "\n".join(line[2:] if line.startswith("# ") else line for line in block.splitlines())
    write_config(EXAMPLE + "\n" + live + "\n")
    cfg = config.load(check_paths=False)
    assert cfg.compact["providers"] == ["claude", "codex"] and providers.enabled(cfg, "codex")


# --- public docs ----------------------------------------------------------------------------------------------------

def test_public_docs_do_not_name_internal_paths():
    pattern = re.compile(r"(^|[\s`(\"'/])internal/")
    texts = {"README section": section(), "README [compact] example": compact_example(), "CHANGELOG 0.66.0": entry(),
             "example": EXAMPLE}
    for name, text in texts.items():
        assert not pattern.search(text), name
    assert pattern.search("see internal/notes.md")                                # positive control
    # nor a decision id, which is an internal name
    for name in ("README section", "CHANGELOG 0.66.0"):
        assert not re.search(r"\bD-\d+\b", texts[name]), name


def test_the_spec_does_not_name_internal_paths():
    pattern = re.compile(r"(^|[\s`(\"'/])internal/")
    assert not pattern.search(spec())
    assert pattern.search("see internal/notes.md")                                # positive control


# --- the spec as amended --------------------------------------------------------------------------------------------

def test_the_spec_carries_the_rulings_of_this_plan_and_the_deferred_table():
    SPEC = spec()
    assert SPEC.count("## Rulings of the 0.66.0 plan\n") == 1
    after = SPEC[SPEC.index("## Rulings of the 0.66.0 plan\n"):]
    flat_after = flat(after)
    nums = re.findall(r"^\| (\d+) \|", after, re.M)
    assert nums == [str(i) for i in range(1, 13)], nums                                  # all twelve, in order
    for need in ("Rescope: every item that needs a logged-in Codex is DEFERRED, not removed", "No `NAMES`/`FORMAT` constant block",
                 "ship although no non-Claude adapter declares an acting capability",
                 "A `[[compact.rule]]` without `providers` is Claude-only", "The threshold clamp is deferred",
                 "The strict READY reader", "The generic handoff move is planned for 0.67.0",
                 "uses `codex resume <sid>` as the installed help shows it", "The TOCTOU",
                 "Switch per provider ships as decision functions", "hidden centrally in `herdr.call`'s error text",
                 "The 0.65.0 deferred minors", "Cost if wrong", "Rulings of the 0.66.0 plan win over the text above",
                 "Gemini keeps one doctor row", "`providers.notice` keeps a one-entry alias",
                 "`N agents named 'x'; add --session`"):
        assert need in flat_after, need
    # the table of what is not decided, from the plan's DEFERRED table, under "Not decided"
    assert SPEC.index("## Not decided") < SPEC.index("### Deferred out of 0.66.0") < SPEC.index("## Rulings of this plan")
    table = flat(SPEC[SPEC.index("### Deferred out of 0.66.0"):SPEC.index("## Rulings of this plan")])
    for need in ("1 second spike", "threshold clamp", "`compact_prompt`", "the TUI exit command", "generic notice variant",
                 "state-file move between Codex profiles", "per-provider failover in `switch.evaluate`",
                 "the effort `-c` key", WAIT, "Gemini 0.67.0 can follow directly"):
        assert need in table, need
    # the measured `codex resume --help` form is in the Findings, with what was and was not verified
    findings = flat(SPEC[SPEC.index("## Findings"):SPEC.index("## The model")])
    for need in ("codex resume --help", "Usage: codex resume [OPTIONS] [SESSION_ID] [PROMPT]", "codex-cli 0.167.2",
                 "Session id (UUID) or session name. UUIDs take precedence if it parses",
                 "**Verified:** the form `codex resume <sid> [-m <model>] [agent_args]`", "**Not verified"):
        assert need in findings, need


def test_the_verified_resume_form_is_the_one_the_code_builds(home, write_config):
    write_config('''version = 1
[[profile]]
name = "work"
env = { CODEX_HOME = "~/.codex_work" }
providers = ["codex"]
[[session]]
name = "sandbox"
profile = "work"
[[project]]
name = "kb"
path = "~/code/kb"
agent = "codex"
model = "m1"
agent_args = ["--search"]
sessions = ["sandbox"]
''')
    cfg = config.load(check_paths=False)
    proj = cfg.project("kb")
    sid = "00000000-0000-0000-0000-000000000000"
    assert codex.CodexAdapter().resume_argv(proj, "kb", sid) == ["resume", sid, "-m", "m1", "--search"]
    assert codex.CodexAdapter().resume_argv(proj, "kb", None) is None                    # no id: no line


def test_the_spec_names_the_verified_resume_form():
    assert "`codex resume <sid> [-m <model>] [agent_args]`" in flat(spec())


# --- no template artifact, exact call counts, exact wording about unlisted agents --------------------------------------

def test_no_template_artifact_in_the_public_docs_and_item_one_carries_the_wait():
    triple = '"' * 3
    for name, text in (("README", README), ("CHANGELOG", CHANGELOG), ("example", EXAMPLE)):
        assert triple not in text and "+W+" not in text, name
    assert triple in f"x = {triple}y{triple}" and "+W+" in "a+W+b"                    # positive control: the patterns match
    block = section().split("nothing beyond three things:", 1)[1]
    item1 = block.split("\n1. ", 1)[1].split("\n2. ", 1)[0]
    assert WAIT in flat(item1) and "`hk restart <name> --dry-run` prints the plan" in flat(item1)


def test_no_template_artifact_in_the_spec():
    triple = '"' * 3
    assert triple not in spec() and "+W+" not in spec()
    assert triple in f"x = {triple}y{triple}" and "+W+" in "a+W+b"                    # positive control: the patterns match


def test_the_restart_lookup_cost_is_the_codes():
    """One `session list` call plus one `agent list` call per running session, with a kind listed (or when the name is not
    among the Claude agents); never "one session list per running session"."""
    for name, text in (("README", flat(section())), ("CHANGELOG", flat(entry()))):
        assert "one `session list` call plus one `agent list` call per running session" in text, name
        assert "one `session list` call and one `agent list` call per running session" not in text, name
        assert "a name that matches nothing asks once more, to say whether its kind is not listed" in text, name
        assert "without the key it does so only when the name is not among the Claude agents" in text, name
        assert "one extra `session list` call per running session" not in text, name
    src = (ROOT / "lib" / "herdr_kit" / "restart.py").read_text(encoding="utf-8")
    body = src.split("def other_agents")[1].split("def provider_rows")[0]
    assert body.count("herdr.sessions()") == 1 and body.count('"agent", "list"') == 1       # the cost the text states


def test_an_unlisted_codex_agent_is_named_in_the_intro_and_change_5():
    log = flat(entry())
    intro = log[:log.index("- `[compact] providers`")]
    assert "the refusal of `hk restart` for an unlisted kind" in intro
    assert "planned for 0.66.0" in intro and "are history" in intro and WAIT in intro      # pointer to the 0.65.0 history lines
    five = log[log.index("5. `hk restart` of a Codex agent"):log.index("6. the README")]
    assert "(listed)" in five and "unlisted: the line to add" in five
    assert "of a listed Codex agent prints" not in log


def test_the_spec_table_names_features_not_plan_tasks():
    SPEC = spec()
    table = SPEC[SPEC.index("### Deferred out of 0.66.0"):SPEC.index("## Rulings of this plan")]
    assert not re.search(r"\bTasks? \d", table), re.findall(r"\bTasks? \d[\d-]*", table)
    assert "SHIPS as candidate filtering and ranking;" in table and "the strict READY reader ship)" in table  # positive control


def test_the_rollout_paragraph_names_the_list_it_means_and_the_class_line_names_the_stop():
    """The Rollout paragraph points at the three changes of 0.65.0 (not at the 0.66.0 list right above it); the CHANGELOG
    class line says how to stop each change: the key for the providers key, no run for same-profile `hk migrate`."""
    rollout = flat(section().split("**Rollout, in this order:**", 1)[1].split("**Rollback, in this order:**", 1)[0])
    assert "the three changes of 0.65.0 (the list at the head of this section)" in rollout
    assert "still get the three changes of 0.65.0" in rollout
    assert "three points above" not in rollout and "three changes above" not in rollout
    assert "Three things reach **every** Codex or Gemini agent" in flat(section())            # the list it names exists
    cls = flat(entry())
    assert "(remove the key; same-profile `hk migrate` has no key: do not run it, or roll back)" in cls
    assert "how to stop it (remove the key)." not in cls
