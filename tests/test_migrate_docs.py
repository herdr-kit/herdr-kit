# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The migration docs say what the code does (v0.64.0): the README section and the command table, the CHANGELOG entry, the
spec as amended to what was built, and the Known limits that the cross-wall table checks.

Every command, flag and doctor row the README names is read back from the parser and from `doctor.py`; the two texts of
the rollback gate that the README quotes are the gate's own; the sentence about two sessions of one profile follows
`migrate.PROBE`; and the spec no longer says what the plan found untrue (the old sentences must not come back)."""
import re
from pathlib import Path

import pytest

from herdr_kit import cli, config, handoff, keys, migrate, migrate_ledger
from docs_text import body, manual
from private_docs import changelog_entry, private_doc

ROOT = Path(__file__).resolve().parents[1]
README = manual()
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
EXAMPLE = (ROOT / "docs" / "examples" / "work-and-private.toml").read_text(encoding="utf-8")
HEADING = "### Moving agents between sessions (`hk migrate`)"
LIB = ROOT / "lib" / "herdr_kit"


def spec():
    """The design spec: a private document, so a test that reads it skips in the exported tree."""
    return private_doc("specs/2026-11-29-migration-design.md")


def flat(text):
    return " ".join(text.split())


def section():
    """The README section: a sibling `###` right after "Placement", before "HQ coordinator"."""
    a = README.index(HEADING + "\n")
    return README[a:README.index("\n### ", a + 1)]


def entry(heading="## 0.64.0"):
    return changelog_entry(CHANGELOG, heading)


def bullet(text, start):
    """The bullet of a changelog entry that starts with `start`, up to the next bullet."""
    a = text.index(start)
    m = re.search(r"\n- ", text[a + 2:])
    return text[a:a + 2 + m.start()] if m else text[a:]


# --- the README names what exists -------------------------------------------------------------------------------

def parser_flags(capsys):
    with pytest.raises(SystemExit):
        cli.main(["migrate", "--help"])
    return sorted(set(re.findall(r"--[a-z][a-z-]*", capsys.readouterr().out)) - {"--help"})


def doctor_rows():
    return sorted(set(re.findall(r'id=f?"(migrate_[a-z_]+)', (LIB / "doctor.py").read_text(encoding="utf-8"))))


def test_readme_names_every_command_flag_and_row(capsys):
    text = flat(section())
    flags = parser_flags(capsys)
    assert {"--agents", "--project", "--all", "--dry-run", "--wait-minutes", "--settle", "--undo", "--force",
            "--json"} <= set(flags)                                  # positive control: the parser is read
    for need in ("hk migrate", "hk migrate status", "hk handoff abort", "migrate/out-<from>.json",
                 "The target must already run", "Nothing runs by itself", "no confirmation prompt", *flags):
        assert need in text, need
    rows = doctor_rows()
    assert {"migrate_ledger_pending", "migrate_ledger_open", "migrate_ghost_pane", "migrate_held_back",
            "migrate_ledger_damaged"} <= set(rows)
    for row in rows:
        if row != "migrate_ledger_check":                            # the catch-all of a failed check
            assert f"`{row}`" in text, row
    # the ledger file is where the code keeps it
    assert str(migrate_ledger.path("s1")).endswith("migrate/out-s1.json")
    assert handoff.WAIT_MINUTES == 10 and re.search(r"`--wait-minutes`[^.]*default 10", text)
    assert re.search(r"Rollback, in this order: 1\. no run in progress \(`hk migrate status`.*"
                     r"2\. every ledger entry settled or undone.*3\. `hk compact install --release v0\.63\.0`", text)


def test_the_command_table_has_the_migrate_rows():
    rows = [line for line in README.splitlines() if line.startswith("| `hk migrate ")]
    assert len(rows) == 2, rows
    first, second = rows
    for need in ("`hk migrate FROM TO (--agents a,b \\| --project p,q \\| --all) [--dry-run] [--wait-minutes N]`",):
        assert need in first, need
    for need in ("hk migrate status [--json]", "--settle FROM", "--undo FROM", "[--agents a,b]", "[--force]"):
        assert need in second, need
    lines = README.splitlines()
    order = [i for i, line in enumerate(lines) if line.startswith("| `hk handoff FROM TO")
             or line.startswith("| `hk migrate ") or line.startswith("| `hk status")]
    assert [lines[i].split()[1].strip("`") + " " + lines[i].split()[2].strip("`") for i in order] == [
        "hk handoff", "hk migrate", "hk migrate", "hk status"]


# --- two sessions of one profile and the probe ---------------------------------------------------------------------

UNMEASURED = "sessions of one profile need the Herdr probe result (not measured yet)"
MEASURED = "two sessions of one profile can migrate: the probe is measured"


def test_readme_says_sessions_of_one_profile_need_the_probe_result_until_it_exists():
    text = flat(section())
    assert UNMEASURED in migrate.SHARED.format(src="a", dst="b")      # the refusal says what the README says
    if migrate.PROBE is None:
        assert UNMEASURED in text and MEASURED not in text
        assert "refuses two sessions of one profile" in text
    else:
        assert MEASURED in text and UNMEASURED not in text


def test_the_probe_sentences_are_told_apart_by_the_constant(monkeypatch):
    """Positive control of the test above: whichever branch the constant picks, the other branch's sentence fails."""
    text = flat(section())
    monkeypatch.setattr(migrate, "PROBE", None)
    assert not ((UNMEASURED in text) and (MEASURED not in text))      # the README of this tree is the measured one
    monkeypatch.setattr(migrate, "PROBE", {"survives_exit": False, "clear": None, "trigger": "x"})
    assert (MEASURED in text) and (UNMEASURED not in text)


def measured_paragraph(text):
    """The README paragraph that tells what was measured: from "What was measured" to the end of its sentence about
    sessions of different profiles. Not the whole section: the Known limits sentence must not stand in for it."""
    a = text.index("What was measured")
    return text[a:text.index("Sessions of different profiles migrate as before.", a)]


def measured_bullet(text):
    return bullet(text, "- `hk migrate` between two sessions of one Claude profile is allowed")


def test_the_probe_text_in_the_docs_matches_the_probe():
    """The README measured paragraph and the CHANGELOG 0.66.0 bullet say what was measured: `/exit`, a kill and a server
    restart leave no record on the pane within 5 s; the attach of a client to a record that outlived the server was not
    measured, and the read-back guards that case. Each fact is read inside that paragraph or bullet, not anywhere."""
    assert migrate.PROBE["survives_exit"] is False and migrate.PROBE["clear"] is None
    assert "attach of a client to a record that outlived the server was not measured" in migrate.PROBE["trigger"]
    readme = flat(section())
    paragraphs = (("README", flat(measured_paragraph(readme))), ("CHANGELOG", flat(measured_bullet(entry("## 0.66.0")))))
    for name, text in paragraphs:
        for need in ("`/exit`", "`kill -9`", "server restart", "within 5 s", "attach", "was not measured", "read-back",
                     "`agent_session`", "not started in `<to>`"):
            assert need in text, (name, need)
    assert "(not measured yet)" not in readme and MEASURED in readme and UNMEASURED not in readme
    # what was seen is not claimed wider: the pane has no `agent_session` in all three; `agent list` is said of `/exit` only
    for name, text in paragraphs:
        assert "no `agent_session` (and, after `/exit`, the agent is gone from `agent list`" in text, name
        assert "no `agent_session` and the agent is gone from `agent list`" not in text, name
        assert "no `agent_session`, the agent is gone from `agent list`" not in text, name
    # the read-back runs once the process is gone: a legitimate migration can be held back once, and what recovers it
    for name, text in paragraphs:
        for need in ("The read-back runs once the process is gone", "the probe sampled at 3-5 s", "held back once",
                     "`hk handoff resume <to>` starts it", "nothing is started twice"):
            assert need in text, (name, need)
    assert "have not been measured, so `hk migrate` refuses two sessions of one profile" not in readme   # the old refusal


def test_the_known_limits_do_not_say_the_agent_list_record_is_unmeasured():
    """The README Known limits used to say whether Herdr keeps an ended agent's record in `agent list` is not measured; the
    probe measured it (gone within 5 s after `/exit`), so the limit says what follows from that."""
    limits = flat(section()[section().index("**Known limits.**"):])
    assert "`--undo` does not clear an ended record's name" in limits                    # the sentence is still there
    assert "is not measured, so `hk up <from>`" not in limits and "in `agent list` is not measured" not in limits
    assert "none is left to clear on a measured Herdr" in limits
    assert "only when the name was seen again" in limits


def numbered_steps(text, name):
    """The three numbered steps of a rollback text ("1. ... 2. ... 3. ..."): the text between the markers, in order."""
    marks = [(m.start(), m.group(1)) for m in re.finditer(r"(?:^|(?<=\s))([123])\. (?=\S)", text)]
    assert [n for _, n in marks] == ["1", "2", "3"], (name, marks)
    ends = [pos for pos, _ in marks[1:]] + [len(text)]
    return [text[a + 3:b].strip() for (a, _), b in zip(marks, ends, strict=True)]


def test_the_step_splitter_is_not_vacuous():
    one, two, three = numbered_steps("x: 1. edit `a`; 2. settle `--settle`, then `install v1`; 3. `install v1`. Done.", "t")
    assert one == "edit `a`;" and two == "settle `--settle`, then `install v1`;" and three == "`install v1`. Done."
    assert "install" in two and three.startswith("`install")      # step 2 naming the install is no step 3: the test below looks at both


def test_the_rollback_text_names_the_settle_step_and_the_returning_refusal():
    """README and CHANGELOG 0.66.0 tell the same rollback: the install gate refuses v0.65.0 while a ledger entry or marker
    written by 0.66.0 exists, so `hk migrate status` and `--settle|--undo` come first, and the same-profile refusal returns."""
    gate = flat((LIB / "migrate_ledger.py").read_text(encoding="utf-8"))
    assert "hk migrate status" in gate and "--settle" in gate and "--undo" in gate         # the gate's own way out
    readme = flat(README[README.index("**Rollback of 0.66.0, in this order:**"):])
    readme = readme[:readme.index("**Known limits.**")]
    log = flat(bullet(entry("## 0.66.0"), "- Rollback note:"))
    for name, text in (("README", readme), ("CHANGELOG", log)):
        for need in ("`hk migrate status`", "`hk migrate --settle <from>`", "`hk migrate --undo <from>`", "refuses",
                     "written by 0.66.0", "two sessions of one", "a migration already made stays made"):
            assert need in text, (name, need)
        one, two, three = numbered_steps(text, name)
        # step 2 is the settle step and names every way out of the gate (a ledger entry: settle or undo; a marker: abandon)
        for need in ("`hk migrate status`", "`hk migrate --settle <from>`", "`hk migrate --undo <from>`",
                     "`hk handoff abandon <to>`", "refuses while such an entry or marker written by 0.66.0 exists"):
            assert need in two, (name, need)
        assert "`hk migrate --settle" not in one and "`hk migrate --settle" not in three, name
        # the order: the settle step is step 2, the install command opens step 3 (step 2 only names it as what refuses)
        assert text.index(two) < text.index(three), name
        assert three.startswith("`hk compact install --release v0.65.0`"), (name, three[:60])
        assert "no data to undo apart from what step 2 settles" in text, name           # the sentence is qualified, not bare
    assert "`hk migrate` between two sessions of one Claude profile is refused again" in readme
    assert "refusal of `hk migrate` between two sessions of one profile is back" in log


# --- nothing runs by itself ----------------------------------------------------------------------------------------

# Words that really deny: a bare `no`, `not` or `only` would pass "The daemon runs it when no session is spare."
NEGATION = re.compile(r"\bnever\b|\bnothing\b|\bdoes not\b|\bdo not\b|\bno daemon\b")


def said_about(text, words=("daemon", "switch", "placement", "hook")):
    """The sentences of the text that name the daemon, the switch, placement or a hook."""
    return [s for s in re.split(r"(?<=[.;])\s+", flat(text)) if any(re.search(rf"\b{w}\b", s) for w in words)]


def test_readme_never_says_the_daemon_or_the_switch_migrates():
    known = bullet(entry(), "- Known limits:")            # the cross-wall bullet is the one of 0.63.0, word for word
    for name, text in (("README", section()), ("CHANGELOG", entry().replace(known, ""))):
        said = said_about(text)
        assert said, name                                             # positive control: it speaks of them
        assert all(NEGATION.search(s) for s in said), [s for s in said if not NEGATION.search(s)]
    assert re.search(r"Nothing runs by itself: the daemon, `hk switch`, placement and the hooks never call it",
                     flat(section()))
    # the checker is not blind: a sentence that says the opposite is caught
    assert not all(NEGATION.search(s) for s in said_about("The daemon moves agents at the weekly limit."))
    for lie in ("The daemon runs it when no session is spare.", "Only the daemon starts it.", "The switch is not shy of it.",
                "The hook calls it, nor does anything else need to."):
        assert not all(NEGATION.search(s) for s in said_about(lie)), lie
    assert all(NEGATION.search(s) for s in said_about("The daemon never calls it."))                  # the control
    # and the code agrees: `migrate.migrate` is reached from the command only, `migrate.run` from the runner's dispatch
    reached = {}
    for f in LIB.glob("*.py"):
        if f.name != "migrate.py":
            for fn in ("plan", "migrate", "run"):
                if re.search(rf"\bmigrate\.{fn}\(", f.read_text(encoding="utf-8")):
                    reached.setdefault(fn, set()).add(f.name)
    assert reached == {"migrate": {"cli.py"}, "run": {"handoff.py"}}, reached


# --- what the handoff does between two sessions of one profile -------------------------------------------------------

HANDOFF_HEADING = "### Moving agents to another session (`hk handoff`)"


def in_place_claims(text):
    """The sentences that say a conversation is resumed in place, from a text about `hk handoff`."""
    return [s for s in re.split(r"(?<=\.)\s+", flat(text)) if "in place" in s and "resum" in s]


def unqualified(sentences):
    """Those sentences that do not tie the in-place resume to `conversation = "resume"`: the default `fresh` handoff still
    starts a new conversation from the state file, so a sentence that says the handoff resumes (in place) without that
    condition is false."""
    return [s for s in sentences if 'conversation = "resume"' not in s]


def handoff_texts():
    readme = README[README.index(HANDOFF_HEADING):README.index("\n### ", README.index(HANDOFF_HEADING) + 1)]
    changelog = bullet(entry(), "- `hk handoff`: the one deliberate change")
    return {"README": readme, "CHANGELOG": changelog}


def handoff_spec_text():
    return " ".join(s for s in re.split(r"(?<=\.)\s+", flat(spec())) if "handoff" in s)


def test_no_text_says_the_default_handoff_resumes_in_place():
    for name, text in handoff_texts().items():
        claims = in_place_claims(text)
        assert claims, name                                     # positive control: each text speaks of it
        assert unqualified(claims) == [], (name, unqualified(claims))
    for name in ("README", "CHANGELOG"):                          # and they say what stays: the default starts a new one
        assert 'by default (`conversation = "fresh"`) the agent still starts a new conversation' in flat(handoff_texts()[name]), name
    assert "nothing is renamed to `.bak` any more" in flat(handoff_texts()["CHANGELOG"])


def test_no_text_says_the_default_handoff_resumes_in_place_in_the_spec():
    claims = in_place_claims(handoff_spec_text())
    assert claims, "spec"                                       # positive control: the text speaks of it
    assert unqualified(claims) == [], ("spec", unqualified(claims))
    assert "by default it still starts a new conversation from the state file" in flat(handoff_spec_text())


def test_the_docs_name_the_two_exceptions_to_no_esc_and_the_precompact_that_cannot_be_taken_back():
    for name, text in (("the README section", flat(section())), ("the CHANGELOG entry", flat(entry()))):
        assert 'no Esc, except answering "Stay" to the exit dialog of an idle agent that already answered READY' in text, name
    readme = flat(section())
    assert "is sent `/compact` before the notice" in readme and "stays compacted: that cannot be taken back" in readme


def test_the_docs_name_the_two_exceptions_to_no_esc_and_the_precompact_that_cannot_be_taken_back_in_the_spec():
    assert "so an agent that then stays has been compacted" in flat(spec())


def test_the_docs_say_the_status_is_read_once_more_before_the_first_exit():
    assert ("after one more look at its status and at its slot in `<to>` (an agent that began work, or whose slot another agent "
            "took, since the verdict stays") in flat(section())


def test_the_docs_say_the_status_is_read_once_more_before_the_first_exit_in_the_spec():
    assert "the slot in <to> is read again too" in flat(spec())
    assert "After a last look at the agents' status (`last_look`" in flat(spec())


def test_the_readme_says_when_the_gate_asks_and_that_a_patch_downgrade_is_refused_too():
    text = flat(section())
    assert "refuse before anything is checked out, read or unpacked while a migrate marker" in text
    assert "a patch downgrade (`v0.64.1` to `v0.64.0`) is refused too" in text and "and there is no flag" in text


def test_the_changelog_does_not_call_the_same_profile_handoff_the_only_changed_behaviour():
    log = flat(entry())
    assert "the one deliberate change, and one new refusal" in log
    assert "The one changed behaviour of an existing command" not in log
    assert "its refusal while a migration names either session needs a migration to exist" in log


def test_the_changelog_does_not_call_the_same_profile_handoff_the_only_changed_behaviour_in_the_spec():
    assert "(each resumes its own conversation when it is still in <from>'s profile" in flat(spec())
    assert "as new conversations when the copy never finished" not in flat(spec())


def test_the_readme_says_any_move_back_ends_the_entries():
    assert ("does a plain `hk handoff <to> <from>` and a way round (`a -> b -> c -> a` clears the entries in `a` and `b`)"
            in flat(section()))


def test_the_one_deliberate_change_also_names_the_refusal_while_a_migration_runs():
    """`hk handoff` also refuses while a migration names <from> or <to> (handoff.plan): the claim of "no other change" says so."""
    assert "with one deliberate change and one new refusal (below)" in flat(entry())
    assert "refuses while a migration names either session" in flat(entry())          # the bullet says what the refusal is


def test_the_one_deliberate_change_also_names_the_refusal_while_a_migration_runs_in_the_spec():
    assert "one new refusal (it refuses while a migration names <from> or <to>)" in flat(spec())


def test_the_in_place_checker_is_not_blind():
    """The positive control of the test above: the old sentences are caught, the corrected one passes."""
    for lie in ("Between two sessions of one Claude profile nothing is copied: since 0.64.0 the conversation is resumed in "
                "place (before, the copy renamed the transcript to `.bak`).",
                "`hk handoff` between two sessions of one profile now resumes in place instead of renaming its transcript."):
        assert unqualified(in_place_claims(lie)), lie
    ok = ('With `conversation = "resume"`, or when no READY confirmed a state file, since 0.64.0 the conversation is resumed '
          'in place; by default the agent starts a new one.')
    assert in_place_claims(ok) and not unqualified(in_place_claims(ok))


def test_the_golden_that_resumes_in_place_sets_resume():
    """The golden test of the one deliberate change sets `conversation = "resume"`: the README says exactly that."""
    text = (ROOT / "tests" / "test_migrate_golden.py").read_text(encoding="utf-8")
    body = text[text.index("def test_a_handoff_between_two_sessions_of_one_profile_now_resumes_in_place"):]
    assert 'conversation = "resume"' in body.split("\ndef ", 2)[0]


def test_the_readme_says_which_texts_a_migration_takes_from_the_handoff_table():
    """The notice is the catalog's (`migrate.prepare`, `migrate.prepare_fresh`); the resume and cancel texts are `[handoff]`'s."""
    text = flat(section())
    assert "the `[handoff]` resume and cancel texts apply to it as they are" in text
    assert "the notice texts (`migrate.prepare`, `migrate.prepare_fresh`) are catalog texts with no config key" in text
    assert "`[handoff]` texts apply to it as they are" not in text           # the old, false sentence
    assert "i18n.message(migrate.notice_id(" in (LIB / "handoff.py").read_text(encoding="utf-8")   # the code agrees


ACTORS = ("switch.py", "compact.py", "hooks.py", "placement.py", "reconcile.py")      # nothing that acts alone
REACH = re.compile(r"from \. import [^#\n]*\bmigrate\b|from \.migrate import|import migrate as|\b_m\.run\(|"
                   r"\bmigrate\.(?:plan|migrate|run|conclude|status)\(")


def test_nothing_that_acts_alone_reaches_the_migration_module():
    """The daemon (`compact.py`), the switch, the hooks, placement and the reconcile never import `migrate` or call into it:
    only `hk migrate` (`cli.py`) and the runner's dispatch (`handoff.py`) do. `migrate.conclude(` is the command's alone."""
    for name in ACTORS:
        text = (LIB / name).read_text(encoding="utf-8")
        assert not REACH.search(text), (name, REACH.search(text).group(0))
    assert REACH.search((LIB / "cli.py").read_text(encoding="utf-8"))            # the control: the command reaches it
    assert REACH.search((LIB / "handoff.py").read_text(encoding="utf-8"))        # and so does the runner's dispatch
    concluding = {f.name for f in LIB.glob("*.py") if f.name != "migrate.py" and "migrate.conclude(" in f.read_text(encoding="utf-8")}
    assert concluding == {"cli.py"}, concluding
    for lie in ("from . import compact, migrate\n", "from .migrate import run\n", "import migrate as m\n", "_m.run(cfg, p)",
                "x = migrate.conclude(cfg, s, None)"):
        assert REACH.search(lie), lie                                            # the pattern is not blind
    assert not REACH.search("from . import compact, migrate_ledger\nlog('hk migrate --undo s')")   # nor does it see the ledger


def test_the_review_wording_fixes_stay():
    """Minor fixes of the Task 11 review: an unknown `--project` refuses (the code's own words), an unreadable marker has
    its true way out, the Herdr resume trigger is not stated as a fact, and `hk config migrate` is told from `hk migrate`."""
    text = flat(section())
    assert "no such project" in (LIB / "migrate.py").read_text(encoding="utf-8")
    assert "a name that is no project of the config refuses the command, `--project: no such project`" in text
    assert "none of `--settle`, `--undo` and `hk handoff abandon` reads it" in text and "delete that file" in text
    assert "probably when a client attaches; that trigger is not measured" in text
    assert "when a client attaches, and two sessions" not in text                   # the old, unqualified claim
    assert "it is not `hk migrate`, which moves agents between sessions" in flat(README)


def test_the_review_wording_fixes_stay_in_the_spec():
    """The spec's command block carries `--force`."""
    text = spec()
    assert "hk migrate --undo <from> [--agents a,b] [--force]" in text and "hk migrate --settle <from> [--agents a,b] [--force]" in text


# --- the placement lines, no config key, no internal path ------------------------------------------------------------

def test_placement_lines_no_longer_point_at_a_future_migrate():
    placement = README[README.index("### Placement\n"):README.index(HEADING)]
    text = flat(placement)
    assert "Placement never moves a running agent; `hk migrate` moves chosen agents on a command" in text
    assert "(`hk migrate`, v0.64.0)" not in text
    assert "until `[switch] join` (a release after v0.64.0)" in text           # the join of the switch stays deferred
    assert "Placement chooses where the agent of a project that is **not running** starts" in text   # control: it is read
    assert "moves no running agent (`hk handoff`, `hk switch` and `hk migrate` do that)" in text


def test_the_readme_autostart_sentence_no_longer_says_the_gate_always_reads_the_lists():
    a = README.index("**Autostart.**")
    text = flat(README[a:README.index("\n**", a + 3)])
    assert "the gate also reads Herdr's session and agent lists, and writes a row" in text      # the part that stays true
    assert re.search(r"It reads nothing for a project whose pool is ambiguous \(a refusal, the project starts as before\) or "
                     r"that placement does not place \(a coordinator, `agent = \"none\"`, fewer than two sessions to "
                     r"choose between\)", text)


def test_the_changelog_corrects_what_0_63_0_said_about_report_mode_in_the_0_64_0_entry():
    new = flat(entry())
    old = flat(entry("## 0.63.0"))
    assert "In `report` and `off` autostart is unchanged" in old       # that sentence of the released entry is left as it was
    assert "the stale sentence of the 0.63.0 entry is left as it was" in new and "the released 0.63.0 entry is left" not in new
    assert re.search(r"Correction to 0\.63\.0: it says autostart is unchanged in `report` and `off`; only `off` is: in "
                     r"`report` the gate reads Herdr's session and agent lists and writes `placement_decision` rows", new)


def test_migrate_adds_one_config_key_and_no_table(home, write_config):
    assert not [k.pattern for k in keys.REGISTRY if k.pattern.split(".")[0] == "migrate"]
    m = re.search(r"<!-- keys:begin.*?-->\n(.*?)\n<!-- keys:end -->", body("trust-levels.md"), re.S)
    table = m.group(1) if m else ""
    assert table == keys.table(markdown=True)
    rows = [r for r in table.splitlines() if "`features.migrate_same_profile`" in r]
    assert rows, "the features.migrate_same_profile row is missing from the README table"
    assert [r for r in table.splitlines() if "migrate" in r] == rows
    assert "No config key" in flat(section()) and "No config key" in flat(entry())
    assert not hasattr(config, "MIGRATE_DEFAULTS")                    # nothing in the loader either
    write_config('[features]\nmigrate_same_profile = "yes"\n')
    with pytest.raises(config.ConfigError) as e:
        config.load()
    assert "features.migrate_same_profile = 'yes': use true or false" in str(e.value)
    write_config("[features]\nmigrate_same_profile = false\n")           # control: a bool loads
    assert config.load().feature("migrate_same_profile") is False


def test_public_docs_do_not_name_internal_paths():
    for name, text in (("the README section", section()), ("the CHANGELOG entry", entry()),
                       ("the example config", EXAMPLE)):
        assert "internal/" not in text, name
    assert "internal/" in "see internal/x"                            # the check is a substring test, not vacuous


def test_public_docs_do_not_name_internal_paths_in_the_spec():
    assert "internal/" not in spec()
    assert "internal/" in "see internal/x"                            # the check is a substring test, not vacuous


# --- Known limits ----------------------------------------------------------------------------------------------------

LIMITS = (
    "unreadable `active-*.json` marker only when its text says `migrate`",    # the gate cannot tell any other kind
    "`hk migrate status` scans only the sessions of the config",
    "only by `install --release` and `--release-file` (older code, a plain `hk compact install` and a `git checkout` of an older tag bypass it)",
    "`--undo` does not clear an ended record's name in <from>",
    "whether Herdr keeps an ended agent's record in `agent list` is not measured",
    "cannot migrate until the probe is measured (`PROBE = None` in the code",
    "a migration moves nothing by itself: no daemon, switch, placement or hook calls it",
)


def test_the_migration_known_limits_bullet_carries_every_fact():
    log = entry()
    text = flat(bullet(log, "- Migration, known limits:"))
    for need in LIMITS:
        assert need in text, need
    assert log.index("- Migration, known limits:") < log.index("- Known limits:")
    # the README paragraph says the same facts
    readme = flat(section()[section().index("**Known limits.**"):])
    for need in ("unreadable `active-*.json` marker only when its text says `migrate`", "`--undo` does not clear an ended record's name",
                 "`hk migrate status` scans only the sessions of the config"):
        assert need in readme, need


def test_the_resume_repoints_the_watches_so_no_document_lists_it_as_a_limit():
    for name, text in (("the README section", flat(section())), ("the CHANGELOG entry", flat(entry()))):
        assert "does not run `follow_watches`" not in text and "does not run the watch repointing" not in text, name
    assert "`hk handoff resume <to>` does it for the agents it starts" in flat(section())


def test_the_resume_repoints_the_watches_so_no_document_lists_it_as_a_limit_in_the_spec():
    text = flat(spec())
    assert "does not run `follow_watches`" not in text and "does not run the watch repointing" not in text, "the spec"
    assert "runs `follow_watches` for the agents it starts" in text


def test_the_undo_is_documented_as_resuming_the_entrys_conversation_not_as_an_untouched_transcript():
    for name, text in (("the README section", flat(section())), ("the CHANGELOG entry", flat(entry()))):
        assert "migrate/back-<from>.json" in text and "--resume <sid>" in text, name
        assert "own untouched" not in text, name
    assert "opens a new conversation" in flat(section())


def test_the_undo_is_documented_as_resuming_the_entrys_conversation_not_as_an_untouched_transcript_in_the_spec():
    text = flat(spec())
    assert "migrate/back-<from>.json" in text and "--resume <sid>" in text, "the spec"
    assert "own untouched" not in text, "the spec"
    assert "starts a new conversation" in text


def test_the_cross_wall_known_limits_bullet_is_word_for_word_the_one_of_0_63_0():
    new, old = bullet(entry(), "- Known limits:"), bullet(entry("## 0.63.0"), "- Known limits:")
    assert new == old and "`hk agents status`" in new                 # equal, and not two empty strings


# --- the rollback gate: the order and the two texts ------------------------------------------------------------------

def test_the_readme_quotes_the_two_texts_of_the_gate_it_enforces(home, monkeypatch):
    monkeypatch.setattr(migrate_ledger, "release", lambda: "0.64.0")
    base = config.state_dir()
    (base / "handoff").mkdir(parents=True)
    marker = base / "handoff" / "active-s2.json"
    marker.write_text('{"from": "s1", "to": "s2", "kind": "migrate", "release": "0.64.0", "move": []}')
    from_marker = migrate_ledger.rollback_refusal("v0.63.0")
    marker.unlink()
    (base / "migrate").mkdir()
    (base / "migrate" / "out-s1.json").write_text('{"kb": {"to": "s2", "sid": "x", "at": 1.0, "release": "0.64.0", '
                                                  '"state": "moved"}}')
    from_ledger = migrate_ledger.rollback_refusal("v0.63.0")
    text = flat(section())
    for quoted, real in (("`<file> was written by v0.64.0; v0.63.0 would read it as a handoff`", from_marker),
                         ("`<file> was written by v0.64.0; v0.63.0 does not read it, so `hk open <from>` could start an "
                          "agent that moved out a second time`", from_ledger)):
        assert quoted in text, quoted
        assert quoted.strip("`").replace("<file> ", "").replace("<from>", "s1") in real, (quoted, real)
    for way in ("`hk migrate status`", "`hk migrate --settle|--undo <from>`", "`hk migrate --settle <from>`",
                "`hk migrate --undo <from>`", "`hk handoff abandon <to>`"):
        assert way in text, way
    assert "hk migrate status" in from_marker and "hk migrate status" in from_ledger          # the gate says the same ways
    assert "hk handoff abandon s2" in from_marker and "hk migrate --settle s1" in from_ledger and "hk migrate --undo s1" in from_ledger
    assert "No flag lifts it" in text and "older release running `install --release` does not see the gate" in text
    assert "a plain `hk compact install` and a `git checkout` of an older tag do not ask it either" in text
    assert "a plain `hk compact install` and a `git checkout` of an older tag do not ask it either" in flat(entry())
    assert "hk handoff abandon s2" in from_marker and "hk migrate --undo s1" in from_ledger


def test_the_readme_quotes_the_two_texts_of_the_gate_it_enforces_in_the_spec():
    assert "do not ask it either" in flat(spec()) and "not a lock" in flat(spec())


# --- the spec says what was built ------------------------------------------------------------------------------------

OLD_SPEC_SENTENCES = (
    "or the process outlived the exit wait: that agent starts fresh from its state file",     # the line-220 case
    "on the **going** agents only (the compact daemon leaves them alone)",
    "no Esc anywhere in a migration.",
    "Written at step 6, so no gap between the exit and the start.",
    "captured from 0.62.1 with `fake_herdr`",
    "`migrate_ledger_open` (info)",
    "with its reason on a `note` line",
    "Two migrations or a migration and a handoff at once: refused in the plan and again at the start of the run.",
    "`test_keys` unchanged and still green",
    'README "Profiles and pools" gets "Moving agents between sessions (hk migrate)"',
    "`hk handoff` does not change by a byte for Claude agents, and for every agent",
)
NEW_SPEC_SENTENCES = (
    # line ~220: a process that outlives its /exit does not start fresh: the agent stays, or is held back (one instance only)
    "A process that outlived the exit wait never starts a second instance: the agent stays in <from> when its claude is in "
    "the pane's foreground (entry removed, cancel text), and is held back when only a shell is in front of a claude that is "
    "still ending (no cancel text, entry and marker kept, nothing started in <to> until `hk handoff resume` finds the "
    "process gone",
    "Holds `<from>/<pane>@hk-handoff` on **every selected** agent",
    "the only Esc is `restart.confirm_exit`'s answer \"Stay\"",
    "written before its `/exit` (`moving`), marked `moved` after it",
    "`PROBE = None`",
    "captured from the v0.63.0 tag",
    "(optional: `hk doctor` has no info state)",
    "on a `pin` line",
    "again at the start of the run (`other_runs`: two runners started together both stand down",
    "except one deliberate case",
    "a sibling `###` after \"Placement\"",
    "`tests/test_trust_levels.py` and `tests/test_layers.py`",
    "the zsh session list after `migrate`",
    "older code running `install --release` does not see the gate",
    "`hk handoff` itself refuses while a migration names <from> or <to>",
    "`migrate_held_back` (warning) for an agent that a kept migration holds back",
    "A `moved` entry refuses a message even for an agent the config declares",
    "`--force` never starts anything past a ledger that cannot be read",
    "or <to> runs and does not answer",
    "A ledger that cannot be read is an error, never an empty ledger",
    "is written and skipped like the handoff's",
    "counts only a row whose pane still has a claude process",
    "their texts are the migration's",
)


def test_the_spec_no_longer_says_what_the_plan_found_untrue():
    text = flat(spec())
    assert "## Rulings" in text and "Ruling: a new command `hk migrate`" in text      # positive control: the spec is read
    for old in OLD_SPEC_SENTENCES:
        assert old not in text, old
    for new in NEW_SPEC_SENTENCES:
        assert new in text, new


def test_the_spec_line_220_case_uses_the_reports_own_word_for_the_outlived_process():
    """The amended sentence and the code agree on what the report says for an agent whose claude outlived its `/exit`."""
    assert migrate.OUTLIVED == "claude still running in its pane after /exit"


def test_the_spec_line_220_case_uses_the_reports_own_word_for_the_outlived_process_in_the_spec():
    assert "claude still running in its pane after /exit" in flat(spec())
