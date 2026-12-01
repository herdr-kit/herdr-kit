# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""REUSE compliance (https://reuse.software, spec 3.x), checked offline and without the `reuse` tool.

Every tracked file either carries both SPDX tags near its top (SPDX-FileCopyrightText and
SPDX-License-Identifier, in its own comment syntax) or is matched by an [[annotations]] path in REUSE.toml.
Every licence named anywhere has its text in LICENSES/<id>.txt. In a tree without .git (the exported public
tree) every file in it is checked. `reuse lint` stays the full check before publishing.
"""

import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REUSE_TOML = ROOT / "REUSE.toml"
HEADER_LINES = 12          # the SPDX tags sit at the top: after a shebang, inside an opening comment
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".managed", "dist"}
# The REUSE spec ignores the licence texts; REUSE.toml carries a header anyway.
IGNORED = re.compile(r"^LICENSES/[^/]+\.txt$")
# REUSE-IgnoreStart
COPYRIGHT = re.compile(r"SPDX-FileCopyrightText: \d{4}(?:-\d{4})? \S")
LICENSE_TAG = re.compile(r"SPDX-License-Identifier: ([A-Za-z0-9.+-]+(?: (?:AND|OR|WITH) [A-Za-z0-9.+-]+)*)")
# REUSE-IgnoreEnd


def tracked_files():
    if shutil.which("git") and (ROOT / ".git").exists():
        out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True, check=True).stdout
        return sorted(p for p in out.decode("utf-8", "surrogateescape").split("\0") if p)
    files = (str(f.relative_to(ROOT)) for f in ROOT.rglob("*")
             if f.is_file() and not SKIP_DIRS.intersection(f.relative_to(ROOT).parts))
    return sorted(files)


def glob_to_regex(pattern):
    """REUSE.toml path glob: `**` matches across `/`, `*` within one path segment, `\\*` is a literal star."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("\\*", i):
            out.append(re.escape("*"))
            i += 2
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def annotations():
    data = tomllib.loads(REUSE_TOML.read_text(encoding="utf-8"))
    assert data.get("version") == 1, "REUSE.toml: version = 1"
    result = []
    for n, ann in enumerate(data.get("annotations", []), 1):
        paths = ann["path"] if isinstance(ann["path"], list) else [ann["path"]]
        result.append((n, paths, ann))
    return result


def covered_by_toml():
    """{tracked file: annotation number} for the files REUSE.toml covers."""
    files = tracked_files()
    out = {}
    for n, paths, _ in annotations():
        for pattern in paths:
            rx = glob_to_regex(pattern)
            for f in files:
                if rx.match(f):
                    out.setdefault(f, n)
    return out


def header(path):
    """The first HEADER_LINES lines of a text file, or None for a binary or undecodable one."""
    raw = (ROOT / path).read_bytes()
    if b"\0" in raw[:8192]:
        return None
    try:
        return "\n".join(raw.decode("utf-8").splitlines()[:HEADER_LINES])
    except UnicodeDecodeError:
        return None


def test_glob_semantics():
    assert glob_to_regex("*.md").match("a.md") and not glob_to_regex("*.md").match("d/a.md")
    assert glob_to_regex("**/CLAUDE.md").match("x/y/CLAUDE.md") and not glob_to_regex("**/CLAUDE.md").match("CLAUDE.md")
    assert glob_to_regex("tests/fixtures/**").match("tests/fixtures/a/b.json")
    assert glob_to_regex("a\\*b").match("a*b") and not glob_to_regex("a\\*b").match("axb")


def test_reuse_toml_is_well_formed():
    for n, paths, ann in annotations():
        assert paths and all(isinstance(p, str) and p for p in paths), f"annotation {n}: path"
        assert ann.get("precedence", "closest") in {"closest", "aggregate", "override"}, f"annotation {n}: precedence"
        for key in ("SPDX-FileCopyrightText", "SPDX-License-Identifier"):
            assert ann.get(key), f"annotation {n}: missing {key}"
        # REUSE-IgnoreStart
        assert COPYRIGHT.match("SPDX-FileCopyrightText: " + str(ann["SPDX-FileCopyrightText"])), f"annotation {n}: copyright"
        # REUSE-IgnoreEnd


def test_every_annotation_path_matches_a_file():
    if not (ROOT / ".git").exists():
        pytest.skip("the exported tree leaves out some annotated files on purpose")
    files = tracked_files()
    stale = [f"annotation {n}: {p}" for n, paths, _ in annotations() for p in paths
             if not any(glob_to_regex(p).match(f) for f in files)]
    assert not stale, "REUSE.toml paths that match no tracked file:\n" + "\n".join(stale)


def test_every_file_has_licensing_information():
    covered = covered_by_toml()
    missing = []
    for path in tracked_files():
        if IGNORED.search(path) or path in covered:
            continue
        text = header(path)
        if text is None:
            missing.append(f"{path}: binary, needs a REUSE.toml annotation")
            continue
        lacks = [tag for tag, rx in (("SPDX-FileCopyrightText", COPYRIGHT), ("SPDX-License-Identifier", LICENSE_TAG))
                 if not rx.search(text)]
        if lacks:
            missing.append(f"{path}: no {' or '.join(lacks)} in the first {HEADER_LINES} lines")
    assert not missing, ("Every file needs SPDX headers at its top or a path in REUSE.toml "
                         "(see REUSE.toml):\n" + "\n".join(missing))


def test_every_license_used_has_its_text():
    used = set()
    for path in tracked_files():
        if IGNORED.search(path):
            continue
        text = header(path)
        if text:
            for expr in LICENSE_TAG.findall(text):
                used.update(t for t in expr.split() if t not in {"AND", "OR", "WITH"})
    used.update(str(ann["SPDX-License-Identifier"]) for _, _, ann in annotations())
    assert used, "no licence found at all"
    missing = sorted(lid for lid in used if not (ROOT / "LICENSES" / f"{lid}.txt").is_file())
    assert not missing, f"LICENSES/<id>.txt missing for: {missing}"
    unused = sorted(p.stem for p in (ROOT / "LICENSES").glob("*.txt") if p.stem not in used)
    assert not unused, f"LICENSES/ holds texts nothing uses: {unused}"


def test_mit_text_matches_license():
    """LICENSES/MIT.txt is the SPDX template of the same text as LICENSE (only the copyright line differs)."""
    ours = (ROOT / "LICENSE").read_text(encoding="utf-8").splitlines()
    spdx = (ROOT / "LICENSES" / "MIT.txt").read_text(encoding="utf-8").splitlines()
    strip = [ln for ln in ours if not ln.startswith("Copyright")]
    assert strip == [ln for ln in spdx if not ln.startswith("Copyright")]
    assert "Copyright (c) <year> <copyright holders>" in spdx
