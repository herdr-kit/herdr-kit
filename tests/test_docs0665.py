# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The reference pages of the next patch release: they name no folder and no plugin that a reader of the public repository
cannot have."""

from docs_text import REFERENCE

# A folder that the public repository does not have, and plugins that a reader cannot install.
UNREACHABLE = ("`internal/`", "delivery-agents-plugin", "shared-memory-plugin", "agentic-roles-plugin")


def test_the_reference_names_no_folder_or_plugin_a_reader_cannot_have():
    pages = {p.name: p.read_text(encoding="utf-8") for p in sorted(REFERENCE.glob("*.md"))}
    found = [(name, word) for name, text in pages.items() for word in UNREACHABLE if word in text]
    assert found == []
    # positive control: the pages were read, and the example line with plugin names is still there
    assert "superpowers" in pages["review-and-judge.md"]
