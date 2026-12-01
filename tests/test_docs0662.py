# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The 0.66.2 clarifications of the 0.66.0 documents say what the code does: the rollout order of `[compact] providers`
(install the release first, then add the key; remove the key first, then install the previous release), and the migration
spec's status of the probe (measured, `migrate.PROBE` holds the result, `features.migrate_same_profile` switches the move off)."""
import re
import tomllib
from pathlib import Path

from herdr_kit import config, migrate

import pytest

from docs_text import manual
from private_docs import changelog_entry, is_private_repo, private_doc
from test_ci_config import CI_YML, gitleaks_command, page_names_the_gitleaks_command

ROOT = Path(__file__).resolve().parents[1]
README = manual()
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")


# The pages the export does not ship. Their names are built from parts, so that no file of the public tree names them
# (a test of the export proves that), the way private_docs.py builds the path of a private design document.
PRIVATE_PAGES = {"publishing": "publish" + "ing.md", "ready": "public-" + "ready.md"}


def private_page(key):
    """A page of docs/ that only the private repository holds (key: `publishing` or `ready`): read only there."""
    if not is_private_repo():
        pytest.skip("a page written for the private repository: it is not in the public tree")
    return (ROOT / "docs" / PRIVATE_PAGES[key]).read_text(encoding="utf-8")


def section(text, heading, level="##"):
    """The body of the Markdown section `heading` (up to the next heading of the same level)."""
    start = text.index(f"\n{level} {heading}\n")
    end = text.find(f"\n{level} ", start + 1)
    return text[start:] if end < 0 else text[start:end]


def flat(text):
    return " ".join(text.split())


def in_order(text, *parts):
    """Each part occurs, each after the end of the one before it."""
    at = 0
    for part in parts:
        i = text.find(part, at)
        assert i >= 0, f"{part!r} not found after offset {at}"
        at = i + len(part)


MIGRATE_HEADING = "Moving agents between sessions (`hk migrate`)"


def test_readme_gives_the_rollout_order_of_the_same_profile_key():
    text = flat(section(README, MIGRATE_HEADING, level="###"))
    parts = ("**Rollout, in this order:**", "install the first public release or newer on every machine that reads the config",
             "an older release rejects an unknown `[features]` key", "then write `migrate_same_profile = false`")
    in_order(text, *parts)
    with pytest.raises(AssertionError):
        in_order(text, parts[3], parts[1])                                # the same words in the opposite order
    with pytest.raises(AssertionError):
        in_order(text, parts[3], parts[2])                                # the claim about the older release comes before the key
    # the paragraph names no release the public tree does not know
    assert "v0.66.1" not in text and "v0.66.2" not in text


def test_readme_and_changelog_give_the_rollout_order_of_the_providers_key():
    for name, text in (("README", flat(README)), ("CHANGELOG", flat(changelog_entry(CHANGELOG, "## 0.66.0")))):
        try:
            in_order(text, "install the release first", "add `providers` to `[compact]`",
                     "remove the key first", "install the previous release")
        except AssertionError as err:
            raise AssertionError(f"{name}: {err}") from None


def test_the_rollout_order_matches_what_the_code_does():
    """The reason the order matters is in the code: the 0.66.0 loader reads `providers` under `[compact]`, and a loader
    without the key refuses it (the 0.65.0 text the rollback quotes)."""
    assert "providers" in config.COMPACT_GLOBAL
    assert "unknown key(s) providers" in flat(README)


def test_the_migration_spec_says_the_probe_was_measured():
    text = flat(private_doc("specs/2026-11-29-migration-design.md"))
    assert "`PROBE = None`" in text                     # the original sentence stays (NEW_SPEC_SENTENCES pins it)
    assert "measured in 0.66.0" in text
    assert "`PROBE` holding the result" in text
    assert "`features.migrate_same_profile`" in text


def test_the_migration_spec_status_agrees_with_the_code():
    assert migrate.PROBE["survives_exit"] is False and migrate.PROBE["clear"] is None
    assert config.FEATURE_DEFAULTS["migrate_same_profile"] is True


# --- the publishing pages say what is true (0.66.2) ----------------------------------------------------------------

def test_the_0_66_1_entry_does_not_say_nothing_to_roll_out():
    entry = flat(changelog_entry(CHANGELOG, "## 0.66.1"))
    assert "nothing to roll out" not in entry
    assert "auto-update installs it" not in entry          # the daemon runs from a released tag: it needs the install
    assert "`hk compact install --release v0.66.1`" in entry
    assert "**no behaviour change**" in entry and "nothing else to do" in entry


def test_public_ready_states_what_the_public_tree_cannot_detect():
    page = private_page("ready")
    debt = flat(section(page, "Remaining debt"))
    assert "six generic" in debt
    for cls in ("organisation and project names", "e-mail domain", "internal paths", "governance wording", "personal folder name"):
        assert cls in debt, cls
    assert "agent and session names, roles, the organisation's e-mail domain" in debt     # "roles" as a class, not as any word
    assert "at each export" in debt and "HERDR_KIT_PUBLIC_TOKENS_FULL" in debt
    assert "A future publishing guard" not in page
    allow = flat(section(page, "The allow-list"))
    assert "check-public-" "tree.sh" in allow and "gitleaks" in allow
    assert "HERDR_KIT_PUBLIC_TOKENS_FULL" in flat(section(page, "The export and zero-debt mode"))


def test_the_six_of_public_ready_is_the_count_of_the_exported_file():
    """The page says six generic patterns stay; the manifest removes every other pattern table of the file."""
    if not is_private_repo():
        pytest.skip("the manifest belongs to the private repository")
    import tomllib
    manifest = (ROOT / "public-exclude.txt").read_text(encoding="utf-8")
    removed = {ln.split()[2].removeprefix("tokens.") for ln in manifest.splitlines()
               if ln.startswith("remove-table tests/public_ready_tokens.toml")}
    names = set(tomllib.loads((ROOT / "tests" / "public_ready_tokens.toml").read_text(encoding="utf-8"))["tokens"])
    assert len(names - removed) == 6, names - removed


def test_publishing_documents_the_new_directives_and_flags():
    page = private_page("publishing")
    text = flat(page)
    assert '| `remove-section FILE "HEADING"`' in page
    assert "fail-closed" in text and "a path that is not there is an export error" in text
    assert "`--no-check`" in text and "this tree must not be published" in text
    assert "HERDR_KIT_PUBLIC_TOKENS_FULL" in text and "a copy kept outside the tree" in text
    # --name also renames the scratch copy of the full token file, and the variable the checks read
    assert "`EXAMPLE_KIT_PUBLIC_TOKENS_FULL`" in text and "scratch copy of the full token file is renamed by the same rules" in text
    assert "`gitleaks` step of `ci.yml`" in text and "gitleaks dir" in text
    assert "`CI_RUNNER` must stay unset in a public repository" in text


def test_the_scan_section_does_not_say_contacts_no_remote_only_when():
    text = flat(private_page("publishing"))
    assert "contacts no remote only when both are installed" not in text
    assert "uses the network only when `ruff` or `reuse` is missing" in text


def test_the_installer_policy_is_true_for_a_reader_of_the_public_repository():
    text = flat(section((ROOT / "docs" / "releases.md").read_text(encoding="utf-8"), "Installer policy"))
    assert "the owner's machine" not in text and "once releases are public" not in text
    assert "`false` (the default today)" in text
    assert "no release has changed that default" in text
    assert "every machine that installs releases" in text
    assert config.RELEASE_DEFAULTS["require_signature"] is False


def test_readme_names_the_key_of_a_same_profile_migrate():
    text = flat(README)
    # not the bare "no config key" the 0.64.0 text had
    assert "No config key is specific to it except one (below), and it has no config table of its own" in text
    assert "The one key is `[features] migrate_same_profile` (default `true`)" in text
    assert "naming the key" in text
    assert config.FEATURE_DEFAULTS["migrate_same_profile"] is True


def test_contributing_points_nowhere_that_the_export_removes():
    """The pointer to the publication page for the DCO check dangled in the public tree (the section is removed there)."""
    text = flat((ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8"))
    assert "public repository is meant to require" not in text
    assert "informational" in text and "required check" in text
    workflow = (ROOT / ".github" / "workflows" / "dco.yml").read_text(encoding="utf-8")
    assert "Informational: the job always succeeds" in workflow


# --- the contributor rules live in CONTRIBUTING.md; no document translation is promised (0.66.2) ---------------------

RULE_LEADS = ("**No organisation, project, agent, session or people names**", "**No personal or machine-specific paths**",
              "**No internal decision ids**", "**English user-facing defaults.**", "**Integration with a specific system is a parameter.**",
              "**Neutral examples**", "**No secrets and no secret-store references**", "**No personal e-mail addresses.**",
              "**No new runtime dependency outside the Python standard library**", "**Commit messages and PR descriptions read as public**",
              "**The installer and the updater do not assume a private remote.**", "**Working files stay out of git.**")


def leads_held_by(text):
    """The rule leads that `text` holds."""
    return [lead for lead in RULE_LEADS if lead in text]


def test_the_rules_for_every_pr_are_in_contributing():
    """Public side: runs in the public tree too."""
    text = flat(section((ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8"), "Rules for every pull request"))
    in_order(text, *RULE_LEADS)
    assert "tests/test_public_ready.py" in text and "tests/public_ready_tokens.toml" in text and "`.gitleaks.toml`" in text
    # positive control: a text without the rules is caught, and a text with one is not missed
    assert leads_held_by("nothing of the kind") == []
    assert leads_held_by("1. **No personal or machine-specific paths** in code") == [RULE_LEADS[1]]


def test_the_private_ready_page_does_not_repeat_the_rules():
    page = private_page("ready")
    assert leads_held_by(flat(page)) == []                    # the rules are written once
    assert "CONTRIBUTING.md" in flat(section(page, "Rules for every PR"))
    # positive control: the leads are what the old list held, so a page that still has the list is caught
    assert leads_held_by("1. **No organisation, project, agent, session or people names** in code") == [RULE_LEADS[0]]


PROMISES = ("README.<lang>", "docs/<lang>/", "[Polski]", "README" ".pl")      # the last is built from parts: no file names it


def promised_translations(text):
    """The phrases of PROMISES that `text` holds: each promises a translated document the tree does not carry."""
    return [phrase for phrase in PROMISES if phrase in text]


def test_no_document_translation_is_promised():
    claude = ROOT / "docs" / "public" / "CLAUDE.md"
    pages = {"README.md": ROOT / "README.md", "CONTRIBUTING.md": ROOT / "CONTRIBUTING.md", "docs/i18n.md": ROOT / "docs" / "i18n.md",
             "CLAUDE.md": claude if claude.is_file() else ROOT / "CLAUDE.md"}
    pages.update({f"docs/reference/{q.name}": q for q in sorted((ROOT / "docs" / "reference").glob("*.md"))})
    for name, path in pages.items():
        assert promised_translations(path.read_text(encoding="utf-8")) == [], name
    assert "translated documents are planned for GitHub Pages" in flat(pages["docs/i18n.md"].read_text(encoding="utf-8"))
    assert sorted(p.name for p in ROOT.glob("README*")) == ["README.md"]
    # positive control: the helper flags a text that holds each phrase
    sample = "English | [Polski](README" ".pl.md); translations: README.<lang>.md and docs/<lang>/page.md"
    assert promised_translations(sample) == list(PROMISES)


def test_the_readme_installer_text_says_what_the_installer_policy_says():
    """The README paragraph on `[release] require_signature` is true for a reader of the public repository and agrees with
    the Installer policy of docs/releases.md: no "the owner's" machine, no "once releases are published", and the same
    statement that no release has changed the default."""
    start = README.index("With `require_signature = false`")
    text = flat(README[start:README.index("The repository is never", start)])
    assert "owner" not in text and "Once releases are published" not in text
    assert "on every machine that installs releases." in text
    assert "The default is meant to become `true` in a later release, as a change of default announced in the changelog" in text
    assert "no release has changed that default yet" in text
    policy = flat(section((ROOT / "docs" / "releases.md").read_text(encoding="utf-8"), "Installer policy"))
    assert "no release has changed that default yet" in policy and "every machine that installs releases" in policy


def test_the_publication_page_names_the_gitleaks_command_ci_runs():
    ci = CI_YML.read_text(encoding="utf-8")
    page = flat(private_page("publishing"))
    assert page_names_the_gitleaks_command(page, ci)
    # positive control: the same check over a ci.yml that runs another command fails
    changed = ci.replace(gitleaks_command(ci), "gitleaks dir . --no-banner")
    assert changed != ci and not page_names_the_gitleaks_command(page, changed)


# --- two stale texts of the 0.66.2 review (0.66.2) ----------------------------------------------------------------------

# The paragraph as the page read before 0.66.2, to run the real check over (a control that cannot fail proves nothing).
OLD_I18N_RULE = ("paths (see the decision page). The Polish catalog keeps two such references only because its texts are "
                 "the ones herdr-kit sent before catalogs existed, byte for byte; they are listed in `tests/public_ready_allow.toml`.")


def i18n_page_is_current(text):
    return ("listed in `tests/public_ready_allow.toml`" not in text and "The Polish catalog carries no such reference" in text
            and "the guard scans it like any other shipped file" in text)


def test_the_i18n_page_states_what_is_true_of_the_polish_catalogue():
    text = flat((ROOT / "docs" / "i18n.md").read_text(encoding="utf-8"))
    assert i18n_page_is_current(text)
    # what the text says is true: the allow-list holds nothing for the catalogue, and the catalogue has no reference
    allow = (ROOT / "tests" / "public_ready_allow.toml").read_text(encoding="utf-8")
    assert "locales" not in allow
    tokens = tomllib.loads((ROOT / "tests" / "public_ready_tokens.toml").read_text(encoding="utf-8"))["tokens"]
    assert tokens, "no token to check the catalogue against"
    catalogue = (ROOT / "lib" / "herdr_kit" / "locales" / "pl.toml").read_text(encoding="utf-8")
    for name, token in tokens.items():
        if name != "polish-diacritics" and "locales" not in token.get("exempt", ""):
            assert not re.search(token["pattern"], catalogue, re.I), name
    # positive control: the same check over the old paragraph fails
    assert not i18n_page_is_current(OLD_I18N_RULE)
    assert not i18n_page_is_current(text.replace("The Polish catalog carries no such reference", "x"))


OLD_RELEASE_PARAGRAPH = "Still open, the project owner's decisions, and the code does not assume an answer: - **Where to publish**"


def release_section_has_no_open_decision(section_text):
    return "Still open" not in section_text and "project owner's decisions" not in section_text


def test_the_readme_release_section_leaves_no_open_owner_decision():
    section_text = flat(README[README.index("### Release archives"):README.index("Follow-up: a `pyproject.toml`")])
    assert release_section_has_no_open_decision(section_text)
    assert "The releases of the public repository are published as GitHub Releases, with no package registry" in section_text
    assert "[Verifying a release](install.md#verifying-a-release)" in section_text and "[docs/releases.md](../releases.md)" in section_text
    # positive control: the same check over the old paragraph fails
    assert not release_section_has_no_open_decision(section_text + " " + OLD_RELEASE_PARAGRAPH)


# --- the 0.66.2 release entry --------------------------------------------------------------------------------------------

def has_bullet(entry, ident):
    return re.search(rf"^- {ident} \S", entry, re.M) is not None


ROLLBACK_PARTS = ("1. remove `features.migrate_same_profile` from the config if it is set",
                  "v0.66.1 rejects an unknown `[features]` key", "2. `hk compact install --release v0.66.1`",
                  "writes no state and no data")
KNOWN_LIMITS = ("the public tree's guard cannot see organisation names", "an e-mail or path form that no token knows",
                "gitleaks in CI depends on the mise install")
OPEN_REQUEST = re.compile(r"the `CI_RUNNER` request to `[a-z-]+` is still open")


def test_the_0_66_2_entry_has_class_rollback_and_known_limits():
    entry = changelog_entry(CHANGELOG, "## 0.66.2")
    text = flat(entry)
    # every finding of the two reviews is a bullet of its own
    for ident in [f"A{i}" for i in range(1, 9)] + [f"B{i}" for i in range(1, 6)]:
        assert has_bullet(entry, ident), f"no bullet for {ident}"
    assert "(A6 below)" in text and "`hk compact install --release v0.66.2`" in text and "auto-update installs it" not in text
    assert "apart from the new default row `features.migrate_same_profile true default` in `hk config show`" in text
    assert "`features.migrate_same_profile`" in text or "`[features] migrate_same_profile`" in text
    assert "publication pages" in text and "export scripts" in text and "Polish README" in text
    assert "`CONTRIBUTING.md`" in text and "`docs/releases.md`" in text and "decisions 1-10" in text
    # the class and its reason, in one sentence
    m = re.search(r"^- Class: operating-condition, because ([^\n]*(?:\n  [^\n]*)*)", entry, re.M)
    assert m, "no 'Class: operating-condition, because ...' bullet"
    reason = flat(m.group(1))
    assert reason.endswith(".") and reason.count(". ") == 0 and "providers.acts" in reason
    # the rollback, in order, with nothing to undo
    rollback = flat(re.search(r"^- Rollback:.*?(?=\n- |\Z)", entry, re.M | re.S).group(0))
    in_order(rollback, *ROLLBACK_PARTS)
    limits = flat(re.search(r"^- Known limits:.*?(?=\n- |\Z)", entry, re.M | re.S).group(0))
    for part in KNOWN_LIMITS:
        assert part in limits, part
    assert OPEN_REQUEST.search(limits)
    # positive controls: each check fails on an entry that lacks the thing
    assert not re.search(r"^- Class: operating-condition, because ", "- Class: normal\n", re.M)
    assert not has_bullet(re.sub(r"^- B3 ", "- B 3 ", entry, flags=re.M), "B3") and not has_bullet(entry, "B6")
    with pytest.raises(AssertionError):
        in_order(rollback, ROLLBACK_PARTS[2], ROLLBACK_PARTS[0])        # the install step before the config step
    assert OPEN_REQUEST.search("the `CI_RUNNER` request to `x` is still open") and not OPEN_REQUEST.search("the request is answered")
