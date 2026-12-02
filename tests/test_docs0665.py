# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The 0.66.5 release: its reference pages name no folder and no plugin that a reader of the public repository cannot have,
its entry says how to go back to 0.66.4, and the version is the same in the three places that carry it."""
import re
import tomllib
from pathlib import Path

from docs_text import REFERENCE
from private_docs import changelog_entry, is_private_repo
from test_docs0663 import bullet
from test_docs0664 import public_changelog

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
VERSION = "0.66.5"

# A folder that the public repository does not have, and plugins that a reader cannot install.
UNREACHABLE = ("`internal/`", "delivery-agents-plugin", "shared-memory-plugin", "agentic-roles-plugin")


def test_the_reference_names_no_folder_or_plugin_a_reader_cannot_have():
    pages = {p.name: p.read_text(encoding="utf-8") for p in sorted(REFERENCE.glob("*.md"))}
    found = [(name, word) for name, text in pages.items() for word in UNREACHABLE if word in text]
    assert found == []
    # positive control: the pages were read, and the example line with plugin names is still there
    assert "superpowers" in pages["review-and-judge.md"]


def test_the_release_entry_says_how_to_go_back():
    assert (ROOT / "VERSION").read_text(encoding="utf-8").strip() == VERSION
    entry = changelog_entry(CHANGELOG, f"## {VERSION}")
    # what a reader copies: each one unbroken in the file
    for command in ("hk compact install --release v0.66.4",
                    "git -C ~/.local/share/herdr-kit checkout --detach v0.66.4",
                    "auto_update = false"):
        assert command in entry, command
    rollback = bullet(entry, "Rollback:")
    # both daemon commands, and when they are refused
    assert "`hk compact install --release-file`" in rollback
    # the files that command reads from beside the archive; without the bundle `require_signature = true` refuses it
    assert "the 0.66.4 archive" in rollback and "`SHA256SUMS`" in rollback and "`SHA256SUMS.sigstore.json`" in rollback
    assert f"Both are refused while `hk migrate` records written by {VERSION} remain" in rollback
    # an installer clone: automatic update is switched off before the checkout
    assert rollback.index("auto_update = false") < rollback.index("checkout --detach v0.66.4")
    # an unpacked archive: the installer of 0.66.4 does not rewrite the shell hook, so its block goes first
    archive = rollback[rollback.index("The command of an unpacked archive"):]
    steps = ("delete the lines from `# >>> herdr-kit >>>` to `# <<< herdr-kit <<<`", "install.sh --in-place",
             "from a terminal", "open a new terminal")
    at = [archive.index(step) for step in steps]
    assert at == sorted(at), archive


def test_the_version_is_the_same_in_the_three_places():
    assert (ROOT / "VERSION").read_text(encoding="utf-8").strip() == VERSION
    plugin = tomllib.loads((ROOT / "plugin" / "herdr-plugin.toml").read_text(encoding="utf-8"))
    assert plugin["version"] == VERSION
    headings = re.findall(r"^## (\S+)", public_changelog(), re.M)
    assert headings, "the public changelog has no version heading"
    assert headings[0] == VERSION
    if is_private_repo():                                                  # the entry sits above the 0.66.4 one
        assert CHANGELOG.index(f"\n## {VERSION}\n") < CHANGELOG.index("\n## 0.66.4\n")
