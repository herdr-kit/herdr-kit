# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The 0.61.0 rollback and inbox statements in the docs say what the code does (HQ review of PR #261)."""
import re
from pathlib import Path

from docs_text import manual
from private_docs import changelog_entry

ROOT = Path(__file__).resolve().parent.parent


def _section(text, start, end):
    a = text.index(start)
    return text[a:text.index(end, a)]


def test_changelog_rollback_covers_machine_toml_and_order():
    text = changelog_entry((ROOT / "CHANGELOG.md").read_text(), "## 0.61.0")
    assert text.index("Rollback warning") < text.index("Rollout order") < text.index("Rollback order")
    flat = " ".join(text.split())
    assert "machine.toml" in flat and "own `env" in flat
    order = flat[flat.index("Rollback order"):]
    assert order.index("1.") < order.index("2.") < order.index("3.") < order.index("install the previous tag")


def test_readme_rollback_covers_machine_toml_and_order():
    text = " ".join(_section(manual(), "### Profiles and pools", "### HQ coordinator").split())
    assert "machine.toml" in text and re.search(r"1\. give each such session its own", text)
    assert text.index("1. give") < text.index("2. in the same edit") < text.index("3. install the previous tag")


def test_readme_does_not_say_inbox_carries_nothing_between_pools():
    """Since 0.62.0 `inbox send`, `inbox list` and `inbox read --as` are all walled, and the README says so."""
    readme = manual()
    section = " ".join(_section(readme, "### Profiles and pools", "### HQ coordinator").split())
    assert not re.search(r"`hk inbox` never carry", section)
    assert "`hk inbox send`" in section and "inbox read --as" in section and "inbox list" in section
    inbox = " ".join(_section(readme, "### Messages between agents", "### Switching profiles").split())
    assert "pool" in inbox and "inbox read --as" in inbox and "refuses another pool" in inbox
    assert "not walled until" not in readme and "until 0.62.0" not in readme and "arrive in 0.62.0" not in readme
    assert "messages stop at" not in readme


def test_inbox_help_says_an_agent_reads_its_own_pool_only(capsys):
    import pytest

    from herdr_kit import cli
    with pytest.raises(SystemExit):
        cli.main(["inbox", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "own pool" in out and "0.62.0" not in out


def test_docs_rollback_names_the_journal():
    """Rolling back an adopt is a command (the journal lists every move with its backup), not a list kept by hand."""
    readme = " ".join(_section(manual(), "### Profiles and pools", "### HQ coordinator").split())
    changelog = " ".join(changelog_entry((ROOT / "CHANGELOG.md").read_text(), "## 0.62.1").split())
    for text in (readme, changelog):
        assert "state/adopt/" in text and "--undo" in text and "backup" in text
        assert "keep the output" not in text and "keep the\noutput" not in text
        assert "name does not say where the file came from" not in text
    assert "v0.61.0" in changelog and "newest first" in changelog and "stop the daemon" in changelog
    assert "newest first" in readme and "stop the daemon" in readme and "install `v0.61.0`" in readme


def _release_texts():
    readme = " ".join(_section(manual(), "### Profiles and pools", "### HQ coordinator").split())
    changelog = " ".join(changelog_entry((ROOT / "CHANGELOG.md").read_text(), "## 0.62.1").split())
    return {"README": readme, "CHANGELOG": changelog}


def test_docs_warn_that_pool_in_state_file_stops_an_older_release_loading_the_config():
    for where, text in _release_texts().items():
        assert re.search(r"`\{pool\}` in `state_file`[^.]*(does not|do not) load on 0\.62\.0 or 0\.61\.0", text), where
        assert "remove `{pool}` from `state_file` before installing an older tag" in text, where


def test_docs_state_what_an_unknown_caller_gets():
    """An agent of no configured session: exit 3 from acting commands and the log/store views, an empty view (exit 0) from
    the other walled views, only on a config with more than one pool."""
    for where, text in _release_texts().items():
        flat = " ".join(text.split())
        assert re.search(r"agent of no configured session[^.]*exit 3[^.]*acting commands", flat), where
        assert re.search(r"other walled views[^.]*empty view[^.]*exit 0", flat), where
        assert "more than one pool" in flat, where
        assert "refused with exit 3 there" not in flat, f"{where}: the Class line over-claims"


def test_docs_do_not_over_claim_the_table_or_the_version_of_the_views():
    changelog = " ".join(_release_texts()["CHANGELOG"].split())
    assert "runs every read-only command" not in changelog
    assert "Since 0.62.0 the read-only views follow the wall" not in " ".join(_release_texts()["README"].split())
    assert re.search(r"`sessions_on_old_count` replaces `sessions_on_old`[^.]*every row", changelog)
    assert re.search(r"`hk msg-policy report`[^.]*(no per-pool grouping|not grouped by pool)", changelog)
