# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""tests/rename_stable.py: a pin by hash holds in the private tree and in a renamed copy, and stays a pin."""

import hashlib
import subprocess
import sys
from pathlib import Path

import pytest
from rename_stable import COMMAND, NAME, PINNED_COMMAND, PINNED_NAME, as_before_rename, pinned_sha

TREE_TOOL = Path(__file__).resolve().parents[1] / "scripts" / "public_tree.py"
TEXT = f"{PINNED_NAME} restart: uruchom `{PINNED_COMMAND} compact`, nie chk ani hkey ani {PINNED_COMMAND}_bin ({PINNED_COMMAND}).\n"


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def test_the_text_as_this_tree_spells_it_has_the_pinned_digest():
    """TEXT is the pinned text; `here` is how a prompt reads in this tree (the same in the private one, renamed in a copy)."""
    here = TEXT.replace(PINNED_NAME, NAME).replace(f"`{PINNED_COMMAND} ", f"`{COMMAND} ").replace(f"({PINNED_COMMAND})", f"({COMMAND})")
    assert pinned_sha(here) == digest(TEXT)
    if (NAME, COMMAND) == (PINNED_NAME, PINNED_COMMAND):
        assert here == TEXT                                                       # the private tree: nothing is mapped


def test_a_renamed_text_is_mapped_back_to_the_pinned_bytes():
    renamed = TEXT.replace(PINNED_NAME, "example-kit").replace(f"`{PINNED_COMMAND} ", "`ek ").replace(f"({PINNED_COMMAND})", "(ek)")
    renamed = renamed.replace(f"{PINNED_COMMAND}_bin", "hk_bin")           # an identifier stays as it was
    assert renamed != TEXT
    assert as_before_rename(renamed, "example-kit", "ek") == TEXT


def test_the_pin_still_catches_a_changed_text():
    """Positive control: the mapping hides the name and the command only; any other change moves the digest."""
    assert pinned_sha(TEXT + "x") != pinned_sha(TEXT)
    assert pinned_sha(TEXT.replace("uruchom", "uruchomić")) != pinned_sha(TEXT)
    assert pinned_sha(TEXT.replace(" compact", " compat")) != pinned_sha(TEXT)
    assert pinned_sha(TEXT.replace("nie chk", "nie chx")) != pinned_sha(TEXT)       # a word that merely contains the command


@pytest.mark.skipif(not TREE_TOOL.is_file(), reason="an exported tree: the rename tool stays private")
def test_the_engine_and_the_mapping_are_inverse(tmp_path):
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "t.txt").write_text(TEXT, encoding="utf-8")
    p = subprocess.run([sys.executable, "-I", str(TREE_TOOL), "rename", str(tree), "--name", "example-kit", "--command", "ek"],
                       capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    renamed = (tree / "t.txt").read_text(encoding="utf-8")
    assert renamed != TEXT and PINNED_NAME not in renamed and "example-kit" in renamed
    assert as_before_rename(renamed, "example-kit", "ek") == TEXT
