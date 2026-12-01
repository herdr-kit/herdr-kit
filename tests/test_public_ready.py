# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Public-readiness guard.

Shipped code and templates are written as if the repository were public: no
organisation, agent or session names, no internal decision ids, no personal
paths, secret references or e-mail addresses, and English user-facing defaults.

Tokens live in tests/public_ready_tokens.toml. Existing debt lives in
tests/public_ready_allow.toml as file -> token -> reason. The guard fails on any
occurrence that is not allow-listed, and on any allow-list entry that is no
longer needed, so the allow-list only shrinks. Rules: CONTRIBUTING.md ("Rules for every pull request").

Zero-debt mode (HERDR_KIT_PUBLIC_ZERO_DEBT=1) checks an exported public tree
(the export runs the guard in this mode): the allow-list must be empty, the scopes listed in
[zero_debt] widen cover every file except [zero_debt] exempt, and a tree
without .git is scanned file by file.
"""

import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

import public_tokens

ROOT = Path(__file__).resolve().parents[1]
TOKENS_FILE = public_tokens.tokens_file()
ALLOW_FILE = ROOT / "tests" / "public_ready_allow.toml"
WORK_DIRS = ("research_notes/", "reports/")
ZERO_DEBT = os.environ.get("HERDR_KIT_PUBLIC_ZERO_DEBT") == "1"
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".managed", "dist"}
EVERYWHERE = ""  # a scope prefix that covers every path (zero-debt mode)


def load_tokens():
    """{name: (pattern, scope prefixes, exempt path pattern or None)}."""
    data = tomllib.loads(TOKENS_FILE.read_text(encoding="utf-8"))
    scopes = data["scopes"]
    tokens = {}
    for name, spec in data["tokens"].items():
        exempt = re.compile(spec["exempt"]) if spec.get("exempt") else None
        tokens[name] = (re.compile(spec["pattern"]), tuple(scopes[spec["scope"]]), exempt)
    return tokens


def load_skip_lines():
    """{token name: compiled `skip_line` pattern} for the tokens that name one."""
    data = tomllib.loads(TOKENS_FILE.read_text(encoding="utf-8"))
    return {name: re.compile(spec["skip_line"]) for name, spec in data["tokens"].items() if spec.get("skip_line")}


def load_allow():
    return tomllib.loads(ALLOW_FILE.read_text(encoding="utf-8"))


def zero_debt_config():
    return tomllib.loads(TOKENS_FILE.read_text(encoding="utf-8")).get("zero_debt", {})


def scanned_tokens():
    """load_tokens(), with the scopes in [zero_debt] widen covering every file in zero-debt mode."""
    tokens = load_tokens()
    if not ZERO_DEBT:
        return tokens
    data = tomllib.loads(TOKENS_FILE.read_text(encoding="utf-8"))
    widen = {name for name, spec in data["tokens"].items() if spec["scope"] in zero_debt_config().get("widen", [])}
    return {name: (tok[0], (EVERYWHERE,), *tok[2:]) if name in widen else tok for name, tok in tokens.items()}


def tracked_files():
    if ZERO_DEBT:
        exempt = set(zero_debt_config().get("exempt", []))
        if not (ROOT / ".git").exists():  # an exported tree: every file in it is published
            files = (str(f.relative_to(ROOT)) for f in ROOT.rglob("*")
                     if f.is_file() and not SKIP_DIRS.intersection(f.relative_to(ROOT).parts))
            return sorted(f for f in files if f not in exempt)
    else:
        exempt = set()
    if shutil.which("git") is None or not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True, check=True).stdout
    return sorted(p for p in out.decode("utf-8", "surrogateescape").split("\0") if p and p not in exempt)


def in_scope(path, prefixes):
    return any(p == EVERYWHERE or path == p or (p.endswith("/") and path.startswith(p)) for p in prefixes)


def applies(path, token):
    """True when `token` (a load_tokens() value) is checked in `path`: in its scope and not exempt."""
    _, scope, exempt = token
    return in_scope(path, scope) and not (exempt and exempt.search(path))


def read_text(path):
    """Text of a tracked file, or None for binaries, symlinks and missing files."""
    full = ROOT / path
    if full.is_symlink() or not full.is_file():
        return None
    raw = full.read_bytes()
    if b"\0" in raw[:8192]:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def scan():
    """{(path, token): [(line_no, line), ...]} with one entry per occurrence (a line with two matches is listed
    twice), so the allow-list counts occurrences, not lines."""
    tokens = scanned_tokens()
    skips = load_skip_lines()
    found = {}
    for path in tracked_files():
        wanted = [(name, tok[0], skips.get(name)) for name, tok in tokens.items() if applies(path, tok)]
        if not wanted:
            continue
        text = read_text(path)
        if text is None:
            continue
        for no, line in enumerate(text.splitlines(), 1):
            for name, rx, skip in wanted:
                if skip and skip.search(line):
                    continue
                for _ in rx.finditer(line):
                    found.setdefault((path, name), []).append((no, line.strip()))
    return found


@pytest.fixture(scope="module")
def findings():
    return scan()


def test_token_file_is_valid():
    data = tomllib.loads(TOKENS_FILE.read_text(encoding="utf-8"))
    assert data["tokens"], "no tokens declared"
    for name, spec in data["tokens"].items():
        assert spec["scope"] in data["scopes"], f"{name}: unknown scope {spec['scope']!r}"
        assert spec.get("why", "").strip(), f"{name}: missing 'why'"
        re.compile(spec["pattern"])
        if "exempt" in spec:
            re.compile(spec["exempt"])
        if "skip_line" in spec:
            re.compile(spec["skip_line"])


def test_skip_line_only_skips_the_spdx_copyright_comment():
    skip = load_skip_lines()
    assert set(skip) == {"polish-diacritics"}, "a new skip_line needs its own controls here"
    rx = skip["polish-diacritics"]
    # REUSE-IgnoreStart
    assert rx.search("# SPDX-FileCopyrightText: 2026 Bogumił Wrona")
    assert rx.search("# SPDX-FileCopyrightText: 2026-2027 Bogumił Wrona")
    for line in ("# SPDX-FileCopyrightText: 2026 Zażółć Gęślą", "# SPDX-FileCopyrightText: 2026 Bogumił Wrona zażółć",
                 "# SPDX-FileCopyrightText: 2026 Bogumił Wrona and Zażółć",
                 'msg = "zażółć # SPDX-FileCopyrightText: 2026 x"', "print('SPDX-FileCopyrightText: 2026 zażółć')",
                 "SPDX-FileCopyrightText: 2026 Zażółć", "    # SPDX-FileCopyrightText: 2026 zażółć",
                 "# zażółć", "# SPDX-License-Identifier: zażółć"):
        assert not rx.search(line), line
    # REUSE-IgnoreEnd


def test_language_token_exempts_only_non_english_catalogs():
    tok = load_tokens()["polish-diacritics"]
    assert not applies("lib/herdr_kit/locales/pl.toml", tok) and not applies("lib/herdr_kit/locales/pt-BR.toml", tok)
    for path in ("lib/herdr_kit/locales/en.toml", "lib/herdr_kit/config.py", "lib/herdr_kit/locales/x/pl.toml",
                 "lib/herdr_kit/locales/pl.toml.py", "lib/herdr_kit/i18n.py"):
        assert applies(path, tok), path
    assert all(applies("lib/herdr_kit/locales/pl.toml", t) for n, t in load_tokens().items()
               if n != "polish-diacritics" and in_scope("lib/herdr_kit/locales/pl.toml", t[1]))   # only language


def _samples(spec):
    miss = spec.get("miss", [])
    return [miss] if isinstance(miss, str) else list(miss)


def test_every_token_declares_a_hit_sample_and_it_matches():
    """Each token carries its own positive control, so the control travels with the token file."""
    tokens = public_tokens.load()["tokens"]
    assert tokens, "no tokens declared"
    for name, spec in tokens.items():
        assert isinstance(spec.get("hit"), str) and spec["hit"].strip(), f"{name}: every token needs a `hit` sample"
        assert re.search(spec["pattern"], spec["hit"]), f"{name} should match {spec['hit']!r}"


def test_misses_do_not_match():
    for name, spec in public_tokens.load()["tokens"].items():
        assert all(isinstance(m, str) for m in _samples(spec)), f"{name}: `miss` is a string or a list of strings"
        for sample in _samples(spec):
            assert not re.search(spec["pattern"], sample), f"{name} should not match {sample!r}"


def test_tokens_match_what_they_should():
    for name, spec in public_tokens.load()["tokens"].items():
        rx = public_tokens.pattern(name)
        assert rx.search(spec["hit"]), f"{name} should match {spec['hit']!r}"
        for sample in _samples(spec):
            assert not rx.search(sample), f"{name} should not match {sample!r}"


def test_the_personal_folder_name_has_its_own_token():
    folder = "dom" + "eny"                           # from parts: the public tree carries no personal folder name
    sample = f"~/projects/foo/{folder}/bar"
    public_tokens.pattern("personal-path-org")       # skips in a tree whose token file does not carry it
    tokens = public_tokens.load()["tokens"]
    assert not tokens["personal-path"]["pattern"].endswith(f"/{folder}/")
    assert not public_tokens.pattern("personal-path").search(sample)
    org = tokens["personal-path-org"]
    assert org["scope"] == "shipped" and org["why"] == "a personal folder name"
    assert public_tokens.pattern("personal-path-org").search(sample)


def test_pattern_accessor_skips_in_a_public_tree_and_fails_in_the_private_one(tmp_path):
    with pytest.raises(pytest.skip.Exception):
        public_tokens.pattern("no-such", root=tmp_path)
    (tmp_path / "public-exclude.txt").write_text("x\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="no-such"):
        public_tokens.pattern("no-such", root=tmp_path)
    assert public_tokens.pattern("decision-id").search("per D-4.1")


def test_the_env_override_is_used_and_fails_closed(tmp_path, monkeypatch):
    monkeypatch.delenv("HERDR_KIT_PUBLIC_TOKENS_FULL", raising=False)
    assert public_tokens.tokens_file() == public_tokens.ROOT / "tests" / "public_ready_tokens.toml"
    other = tmp_path / "full.toml"
    other.write_text('[tokens.only-here]\npattern = "zzz"\nscope = "shipped"\nwhy = "x"\nhit = "zzz"\n', encoding="utf-8")
    monkeypatch.setenv("HERDR_KIT_PUBLIC_TOKENS_FULL", str(other))
    assert public_tokens.tokens_file() == other
    assert set(public_tokens.load()["tokens"]) == {"only-here"}
    monkeypatch.setenv("HERDR_KIT_PUBLIC_TOKENS_FULL", str(tmp_path / "missing.toml"))
    with pytest.raises(OSError):
        public_tokens.load()


def test_the_full_token_file_extends_the_public_one():
    """The export checks with the untrimmed token file from outside the tree: every token of this tree's own file must be
    in it with the same pattern, so a wrong file cannot be passed in. Without the variable there is no full file."""
    if public_tokens.ENV not in os.environ:
        pytest.skip(f"{public_tokens.ENV} is not set: this tree's own token file is the one in use")
    own = tomllib.loads((ROOT / "tests" / "public_ready_tokens.toml").read_text(encoding="utf-8"))["tokens"]
    full = public_tokens.load()["tokens"]
    assert own, "the tree's own token file declares no tokens"
    missing = sorted(set(own) - set(full))
    assert not missing, f"the full token file lacks tokens of this tree: {missing}"
    differing = sorted(name for name, spec in own.items() if full[name]["pattern"] != spec["pattern"])
    assert not differing, f"the full token file has other patterns for: {differing}"


def test_private_doc_helper_builds_its_path_from_parts():
    text = (Path(__file__).resolve().parent / "private_docs.py").read_text(encoding="utf-8")
    assert not load_tokens()["dangling-spec"][0].search(text), "the helper must stay out of the debt"


def test_allow_list_is_well_formed():
    tokens = load_tokens()
    tracked = set(tracked_files())
    for path, entries in load_allow().items():
        assert path in tracked, f"allow-list names an untracked file: {path}"
        assert isinstance(entries, dict) and entries, f"{path}: needs token = {{count, reason}} entries"
        for token, entry in entries.items():
            assert token in tokens, f"{path}: unknown token {token!r}"
            assert applies(path, tokens[token]), f"{path}: token {token!r} does not apply to this file"
            assert isinstance(entry, dict) and set(entry) == {"count", "reason"}, f"{path}: {token} needs count and reason"
            assert isinstance(entry["count"], int) and entry["count"] > 0, f"{path}: {token} count must be > 0"
            assert isinstance(entry["reason"], str) and entry["reason"].strip(), f"{path}: {token} needs a reason"


def test_no_new_org_specific_content(findings):
    if ZERO_DEBT:
        assert tracked_files(), "zero-debt mode: nothing to scan (the tree holds no file besides the exempt ones); an empty tree is not a clean one"
    allow = {} if ZERO_DEBT else load_allow()
    new = {k: v for k, v in findings.items()
           if len(v) > allow.get(k[0], {}).get(k[1], {}).get("count", 0)}
    summary = [f"{len(hits):5d}  {path}  [{token}]" for (path, token), hits in sorted(new.items())]
    lines = [f"{path}:{no}: [{token}] {text[:120]}" for (path, token), hits in sorted(new.items()) for no, text in hits]
    where = "the exported public tree (zero-debt mode)" if ZERO_DEBT else "shipped code or public docs"
    assert not lines, (
        f"Organisation-specific or non-English content in {where} (see CONTRIBUTING.md).\n"
        "Make it generic or move it to config; do not extend the allow-list for new code.\n"
        f"{len(lines)} occurrences in {len({p for p, _ in new})} files:\n" + "\n".join(summary) + "\n\n" + "\n".join(lines)
    )


def test_zero_debt_allow_list_is_empty():
    if not ZERO_DEBT:
        pytest.skip("only in zero-debt mode (HERDR_KIT_PUBLIC_ZERO_DEBT=1)")
    left = sorted(f"{path}: {token} = {e['count']}" for path, entries in load_allow().items() for token, e in entries.items())
    assert not left, "A public tree carries no allow-listed debt; still in tests/public_ready_allow.toml:\n" + "\n".join(left)


def test_zero_debt_no_placeholders_left():
    """Values only the owner can fill in (copyright holder, contacts) block a public tree."""
    if not ZERO_DEBT:
        pytest.skip("only in zero-debt mode (HERDR_KIT_PUBLIC_ZERO_DEBT=1)")
    pattern = zero_debt_config().get("placeholder")
    if not pattern:
        pytest.skip("no [zero_debt] placeholder pattern")
    rx = re.compile(pattern)
    left = [f"{path}:{no}: {line.strip()[:120]}" for path in tracked_files() if (text := read_text(path)) is not None
            for no, line in enumerate(text.splitlines(), 1) if rx.search(line)]
    hint = ("\nthe owner has not been filled in: export with --owner and --repo"
            if any(re.search(r"<(?:OWNER|REPO)>", line) for line in left) else "")
    assert not left, "Placeholders the owner must fill in before publication:\n" + "\n".join(left) + hint


def test_zero_debt_config_is_valid():
    data = tomllib.loads(TOKENS_FILE.read_text(encoding="utf-8"))
    zd = data.get("zero_debt", {})
    assert set(zd) <= {"widen", "exempt", "placeholder"}, f"[zero_debt]: unknown keys {set(zd) - {'widen', 'exempt', 'placeholder'}}"
    re.compile(zd.get("placeholder", "x"))
    assert all(s in data["scopes"] for s in zd.get("widen", [])), "[zero_debt] widen names an unknown scope"
    assert all((ROOT / f).is_file() for f in zd.get("exempt", [])), "[zero_debt] exempt names a missing file"


def test_allow_list_only_shrinks(findings):
    if ZERO_DEBT:
        pytest.skip("zero-debt mode allows nothing; see test_zero_debt_allow_list_is_empty")
    stale = [f"{path}: {token}: allowed {e['count']}, found {len(findings.get((path, token), []))}"
             for path, entries in load_allow().items() for token, e in entries.items()
             if len(findings.get((path, token), [])) < e["count"]]
    assert not stale, ("Debt went down; lower the count (delete the entry at zero) in tests/public_ready_allow.toml:\n"
                       + "\n".join(stale))


def test_work_dirs_are_gitignored():
    lines = {ln.strip() for ln in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()}
    missing = [d for d in WORK_DIRS if d not in lines and "/" + d not in lines]
    assert not missing, f".gitignore must list {missing}"
