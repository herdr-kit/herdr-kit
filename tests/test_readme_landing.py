# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The README is a landing page that sells the tool: a hero (badges, one value sentence, three benefits, the one install command,
a picture of the demo), who it is for, six benefits that link to their proof, a quick start, a table and the links.

The manual is in docs/reference/ and the proof of each benefit is in docs/reference/proofs.md. Every statement of the landing
page that can be checked is checked here: the hero against the tree and the `hk` subcommands, the demo block against the demo
script's output, the proof page against files and `hk` subcommands that exist, the table against `hk config keys`, the install
and verification sentences against install.sh and the release code, the links against the tree."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import docs_text
from test_docs_links import scan_links

ROOT = Path(__file__).resolve().parents[1]
README_PATH = ROOT / "README.md"
LAUNCHER = ROOT / "bin" / "herdr-kit"
DEMO = ROOT / "docs" / "demo" / "demo.sh"
DEVELOPMENT = ROOT / "docs" / "reference" / "development.md"
TOOLS = ("sh", "env", "mkdir", "mktemp", "rm", "awk", "sed", "git", "dirname", "cat", "date")

TITLE = "# herdr-kit"
H_WHO, H_WHY, H_QUICK, H_TABLE, H_DOCS = ("## Who is it for", "## Why herdr-kit", "## Quick start", "## Core and extras",
                                          "## Documentation")
PROOFS = "proofs.md"
H_PROOFS = "## What each claim rests on"
# A repository path in backticks: has a slash, or ends in a file extension the repository uses.
PATH_TOKEN = re.compile(r"^[\w.-]+(?:/[\w.-]+)+/?$|^[\w-]+\.(?:py|md|toml|sh|json|yml)$")
HK_TOKEN = re.compile(r"^hk ([a-z][a-z-]*)")
CODE = re.compile(r"`([^`\n]+)`")


def text() -> str:
    return README_PATH.read_text(encoding="utf-8")


def body_lines(name: str) -> list[str]:
    return docs_text.section(text(), name).splitlines()[1:]


def flat(value: str) -> str:
    return " ".join(value.split())


def library_env() -> dict[str, str]:
    """What a stripped environment must keep for the interpreter to start: a toolcache Python (setup-python on a CI runner) is a
    shared-library build that finds libpython through LD_LIBRARY_PATH. Read when called, so a test can set it."""
    return {k: os.environ[k] for k in ("LD_LIBRARY_PATH",) if k in os.environ}


def launcher_env(home: Path) -> dict[str, str]:
    return {"PATH": os.environ["PATH"], "HOME": str(home), "HERDR_KIT_PYTHON": sys.executable, "PYTHONDONTWRITEBYTECODE": "1",
            **library_env()}


def launcher(*args: str, home: Path) -> str:
    """Output of the launcher in a throwaway HOME (never the caller's), with the interpreter of this test run."""
    env = launcher_env(home)
    p = subprocess.run([str(LAUNCHER), *args], env=env, capture_output=True, text=True, timeout=120, cwd=str(home))
    assert p.returncode == 0, p.stderr
    return p.stdout


@pytest.fixture(scope="module")
def subcommands(tmp_path_factory) -> set[str]:
    out = launcher("--help", home=tmp_path_factory.mktemp("help-home"))
    subs = set(re.findall(r"^    ([a-z][a-z-]*)\s", out, re.M))
    assert {"add", "open", "doctor", "inbox", "compact"} <= subs, subs
    return subs


@pytest.fixture(scope="module")
def config_keys(tmp_path_factory) -> set[str]:
    out = launcher("config", "keys", home=tmp_path_factory.mktemp("keys-home"))
    keys = {line.split()[0] for line in out.splitlines() if line.strip()}
    assert "features.hq" in keys and "compact" in keys, sorted(keys)[:5]
    return keys


@pytest.fixture(scope="module")
def defaults(tmp_path_factory) -> dict[str, object]:
    """The default value of every key the code defines, as `hk config show --json` reports it for a home with no config."""
    out = launcher("config", "show", "--json", home=tmp_path_factory.mktemp("show-home"))
    found = {row["key"]: row["value"] for row in json.loads(out) if row["layer"] == "default"}
    assert found["features.auto_update"] is True and found["compact.enabled"] is False, found
    return found


def key_is_known(key: str, keys: set[str]) -> bool:
    """A key is known when the registry names it or a table above it (`compact` covers `compact.enabled`)."""
    parts = key.split(".")
    return any(".".join(parts[:n]) in keys for n in range(1, len(parts) + 1))


# --- shape ------------------------------------------------------------------------------------------------------------------

def test_the_readme_is_a_landing_page_of_the_planned_shape():
    """A landing page, not a manual: the hero, the picture and the six benefits take room, the manual stays in docs/reference/.
    Past 300 lines the page would be the manual again, which is what the review of the first version objected to."""
    lines = text().splitlines()
    assert 200 <= len(lines) <= 300, len(lines)
    assert TITLE in lines
    mask = docs_text.fence_mask(lines)
    h2 = [line for n, line in enumerate(lines) if line.startswith("## ") and not mask[n]]
    assert h2 == [H_WHO, H_WHY, H_QUICK, H_TABLE, H_DOCS]
    assert lines.index(TITLE) < lines.index(H_WHO)


def test_the_readme_is_english_without_polish_letters():
    # The SPDX comment names the author; it is a name, not text of the page.
    prose = re.sub(r"\A\s*<!--.*?-->", "", text(), count=1, flags=re.S)
    assert not re.search("[ąćęłńóśźżĄĆĘŁŃÓŚŹŻ]", prose)


def test_no_promise_the_page_cannot_keep():
    low = text().lower()
    assert "no behaviour change" not in low and "no behavior change" not in low
    assert "gh api" not in low and not re.search(r"\bprivate\b", low)
    # the demo is said to be reproducible by its script, not to work on every machine
    assert "on every machine" not in low and "any machine" not in low


# --- the hero ---------------------------------------------------------------------------------------------------------------

CURL_LINE = re.compile(r"^curl -fsSL https://raw\.githubusercontent\.com/[\w.<>-]+/[\w.<>-]+/main/install\.sh \| sh$")
IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")
# the three badges, in order: the CI workflow (linking to its page), the licence, the latest release. The owner and the repository
# are read from the page, never written in this test: the export fills them in.
BADGE_URLS = (
    re.compile(r"^https://github\.com/([\w.-]+)/([\w.-]+)/actions/workflows/ci\.yml/badge\.svg$"),
    re.compile(r"^https://img\.shields\.io/github/license/([\w.-]+)/([\w.-]+)$"),
    re.compile(r"^https://img\.shields\.io/github/v/release/([\w.-]+)/([\w.-]+)$"),
)
HERO_LINES = 30          # the install line and the next step are on the first screen


def hero_problems(page: str) -> list[str]:
    """What is wrong with the top of the page: SPDX comment, title, a badge line of exactly three image links, one value sentence,
    exactly three one-line benefit bullets, the install command in a fenced `sh` block, the next step, then the picture; the
    install line and the next step within the first HERO_LINES lines."""
    lines = page.splitlines()
    problems: list[str] = []
    if not (lines[:1] == ["<!--"] and lines[1].startswith("SPDX-FileCopyrightText:") and lines[2].startswith("SPDX-License-Identifier:")
            and lines[3] == "-->"):
        problems.append("no SPDX comment at the top")
    end = next((n for n, line in enumerate(lines) if line.startswith("## ")), len(lines))
    blocks: list[tuple[int, list[str]]] = []
    for n, line in enumerate(lines[4:end], 4):
        if line.strip():
            if blocks and blocks[-1][0] + len(blocks[-1][1]) == n:
                blocks[-1][1].append(line)
            else:
                blocks.append((n, [line]))
    if len(blocks) < 7:
        return [*problems, f"{len(blocks)} blocks above the first section, expected the title, badges, value sentence, bullets, "
                "install block, next step and picture"]
    title, badges, value, bullets_, install, then, picture = (b[1] for b in blocks[:7])
    if title != [TITLE]:
        problems.append(f"the title block is {title!r}")
    images = IMAGE.findall(" ".join(badges))
    if len(badges) != 1 or len(images) != 3:
        problems.append(f"the badge line holds {len(images)} image links, expected 3 on one line")
    else:
        owners = set()
        for (alt, url), pattern in zip(images, BADGE_URLS, strict=True):
            m = pattern.match(url)
            if not alt or not m:
                problems.append(f"badge {url!r} does not match {pattern.pattern}")
            else:
                owners.add(m.groups())
        if len(owners) > 1:
            problems.append(f"the badges name different repositories: {sorted(owners)}")
        link = re.match(r"^\[!\[[^\]]+\]\(([^)]+)\)\]\(([^)]+)\)", badges[0])
        if not link or re.sub(r"/badge\.svg$", "", link.group(1)) != link.group(2):
            problems.append("the CI badge does not link to its workflow page")
    if len(value) != 1 or value[0].startswith(("-", "`", "!", "[", "<")) or not value[0].endswith("."):
        problems.append(f"the value sentence is not one line of prose: {value!r}")
    if len(bullets_) != 3 or not all(b.startswith("- ") and len(b) <= 160 and b.endswith(".") for b in bullets_):
        problems.append(f"expected 3 one-line benefit bullets, found {bullets_!r}")
    if len(install) != 3 or install[0] != "```sh" or not CURL_LINE.match(install[1]) or install[2] != "```":
        problems.append(f"the install command is not alone in a fenced sh block: {install!r}")
    elif blocks[4][0] + 2 > HERO_LINES:
        problems.append(f"the install line is on line {blocks[4][0] + 2}, not within the first {HERO_LINES}")
    if len(then) != 1 or not then[0].startswith("Then `hk add` and `hk open`"):
        problems.append(f"the next step is not one line starting 'Then `hk add` and `hk open`': {then!r}")
    elif blocks[5][0] + 1 > HERO_LINES:
        problems.append(f"the next step is on line {blocks[5][0] + 1}, not within the first {HERO_LINES}")
    if len(picture) != 1 or not IMAGE.fullmatch(picture[0]):
        problems.append(f"the picture is not one image on a line of its own: {picture!r}")
    return problems


def test_the_top_of_the_page_is_the_hero():
    assert hero_problems(text()) == []


def test_the_hero_checker_reports_what_is_wrong():
    page = text()
    assert hero_problems(page) == []
    lines = page.splitlines()

    def variant(old: str, new: str) -> str:
        assert old in page, old
        return page.replace(old, new, 1)

    badge_line = next(line for line in lines if line.startswith("[!["))
    license_badge = re.search(r"!\[[^\]]*\]\(https://img\.shields\.io/github/license/[^)]+\)", badge_line).group(0)
    assert hero_problems(variant(badge_line, badge_line + " " + license_badge)) == [
        "the badge line holds 4 image links, expected 3 on one line"]
    assert hero_problems(variant(license_badge, "")) == ["the badge line holds 2 image links, expected 3 on one line"]
    assert hero_problems(variant("/actions/workflows/ci.yml/badge.svg", "/actions/workflows/other.yml/badge.svg"))[0].startswith(
        "badge 'https://github.com/")
    page_url = re.search(r"\)\]\((https://[^)]+/ci\.yml)\)", badge_line).group(1)
    assert hero_problems(variant(f"]({page_url})", "](https://example.org/x)")) == ["the CI badge does not link to its workflow page"]
    bullet = next(line for line in lines if line.startswith("- "))
    assert len(hero_problems(variant(bullet, bullet + "\n" + bullet))) == 1
    assert len(hero_problems(variant(bullet + "\n", ""))) == 1
    assert len(hero_problems(variant(bullet, bullet[:-1] + " more" * 40 + "."))) == 1
    install = next(line for line in lines if CURL_LINE.match(line))
    assert len(hero_problems(variant("```sh\n" + install, "```text\n" + install))) == 1
    assert len(hero_problems(variant("Then `hk add` and `hk open`", "Then open it"))) == 1
    assert hero_problems(variant("<!--\nSPDX", "<!--\nXSPDX")) == ["no SPDX comment at the top"]
    # the install line pushed below the first 30 lines
    padded = page.replace(f"{TITLE}\n", f"{TITLE}\n" + "\n" * 20, 1)
    assert any("not within the first" in problem for problem in hero_problems(padded))


def test_the_badges_name_a_workflow_that_exists_and_the_repository_of_the_install_line():
    top = "\n".join(text().splitlines()[:HERO_LINES])
    urls = [url for _alt, url in IMAGE.findall(top)]
    owner_repo = {m.groups() for url, pattern in zip(urls, BADGE_URLS, strict=False) if (m := pattern.match(url))}
    assert len(owner_repo) == 1, urls
    owner, repo = next(iter(owner_repo))
    curl = re.search(r"raw\.githubusercontent\.com/([\w.<>-]+)/([\w.<>-]+)/main/install\.sh", top)
    assert curl and (curl.group(1), curl.group(2)) == (owner, repo), curl and curl.groups()
    assert (ROOT / ".github" / "workflows" / "ci.yml").is_file()
    assert f"https://github.com/{owner}/{repo}/actions/workflows/ci.yml)" in top        # the badge links to the workflow page


def test_the_hero_says_only_what_the_code_does(subcommands, defaults):
    page = text()
    top = "\n".join(page.splitlines()[:HERO_LINES])
    for token in CODE.findall(top):
        sub = HK_TOKEN.match(token)
        if sub:
            assert sub.group(1) in subcommands, token
    assert "`hk add`" in top and "`hk open`" in top
    value = next(line for line in page.splitlines()[4:] if line and not line.startswith(("#", "[", "!", "<")))
    assert value == "Run a team of coding agents, one per repository, from one config file."
    # what the sentence and the bullets promise: one workspace per project with the project's agent, opened by one command
    quick = flat(docs_text.section(page, H_QUICK))
    benefits = [line for line in page.splitlines()[:HERO_LINES] if line.startswith("- ")]
    assert len(benefits) == 3
    assert "message" in benefits[1] and "coordinator" in benefits[1]
    assert "compact" in benefits[2] and len(benefits[2]) <= 160
    assert "dry run" in benefits[2]            # the daemon only logs until dry_run is turned off (the Why item says the same)
    # what `hk open` starts: the code and the documented default decide, not the README. `[defaults] autostart` is empty by default,
    # so `hk open` creates the workspaces and starts no agent unless the project is in `autostart`; `hk start <project>` starts one.
    assert defaults["defaults.autostart"] == []
    configuration = docs_text.body("configuration.md")
    assert re.search(r"^autostart = \[\]\s+# projects whose agent starts when the session starts", configuration, re.M)
    assert "`hk open`" in benefits[0] and "workspace" in benefits[0] and "`autostart`" in benefits[0], benefits[0]
    assert "starts its agent" not in benefits[0]
    then = next(line for line in page.splitlines() if line.startswith("Then `hk add` and `hk open`"))
    assert "`hk start`" in then and "`autostart`" in then and "each with its agent" not in then, then
    assert ("`hk open` creates a Herdr workspace for each project and starts the agents of the projects in `autostart`; "
            "`hk start <project>` starts any other.") in quick
    assert "and starts its agent" not in page and "each with its agent" not in page      # the claim that is false with the defaults
    assert "start" in subcommands


def test_who_it_is_for_is_two_to_four_lines_and_names_the_agents_and_the_single_file():
    body = [line for line in body_lines(H_WHO) if line.strip()]
    assert 2 <= len(body) <= 4, body
    said = flat(" ".join(body))
    for word in ("Claude Code", "Codex", "Gemini", "repositories", "one file"):
        assert word in said, word


# --- the demo ---------------------------------------------------------------------------------------------------------------

def demo_block() -> str:
    m = re.search(r"<!-- demo:begin -->\n```[a-z]*\n(.*?)```\n<!-- demo:end -->", text(), re.S)
    assert m, "the demo block is not a fenced block between the demo:begin and demo:end markers"
    return m.group(1)


def demo_env(bin_dir: Path, home: Path) -> dict[str, str]:
    return {"PATH": str(bin_dir), "HOME": str(home), **library_env()}


def test_the_stripped_environments_of_these_tests_keep_the_library_path(monkeypatch, tmp_path):
    monkeypatch.delenv("LD_LIBRARY_PATH", raising=False)
    assert "LD_LIBRARY_PATH" not in launcher_env(tmp_path) and "LD_LIBRARY_PATH" not in demo_env(tmp_path, tmp_path)
    monkeypatch.setenv("LD_LIBRARY_PATH", str(tmp_path))
    assert launcher_env(tmp_path)["LD_LIBRARY_PATH"] == str(tmp_path)
    assert demo_env(tmp_path, tmp_path) == {"PATH": str(tmp_path), "HOME": str(tmp_path), "LD_LIBRARY_PATH": str(tmp_path)}


def demo_output(tmp_path: Path) -> str:
    """The script's stdout, run as the README says (`sh docs/demo/demo.sh`) with a PATH of symlinks to the few tools it needs."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in TOOLS:
        found = next((Path(d) / name for d in os.environ["PATH"].split(os.pathsep) if (Path(d) / name).is_file()), None)
        if found is None:
            pytest.skip(f"{name} is not installed")
        (bin_dir / name).symlink_to(found)
    (bin_dir / "python3").symlink_to(os.path.realpath(sys.executable))
    home = tmp_path / "caller-home"
    home.mkdir()
    p = subprocess.run(["sh", str(DEMO)], env=demo_env(bin_dir, home), capture_output=True, text=True,
                       timeout=120, cwd=str(ROOT))
    assert p.returncode == 0, p.stderr
    return p.stdout


def test_the_demo_block_is_the_demo_output(tmp_path):
    assert demo_block() == demo_output(tmp_path)


def test_the_page_says_how_the_demo_was_made_and_what_is_replaced():
    lines = text().splitlines()
    end = lines.index("<!-- demo:end -->")
    after = " ".join(lines[end + 1:end + 8])
    assert "sh docs/demo/demo.sh" in after
    for replaced in ("`~`", "`<id>`", "`<time>`"):
        assert replaced in after, replaced
    assert "`HK`" in after            # the variable that points the script at another launcher
    assert (ROOT / "docs" / "demo" / "demo.sh").is_file()


# --- install ----------------------------------------------------------------------------------------------------------------

def test_one_install_command_at_the_top_and_the_quick_start_says_what_a_piped_installer_needs():
    lines = text().splitlines()
    commands = [n for n, line in enumerate(lines) if "install.sh | sh" in line]
    assert len(commands) == 1, commands
    assert CURL_LINE.match(lines[commands[0]]), lines[commands[0]]
    assert commands[0] < HERO_LINES                    # the one command is in the hero, not in the Quick start
    assert len(re.findall(r"curl[^\n]*\|\s*sh", text())) == 1
    assert lines[commands[0] - 1] == "```sh" and lines[commands[0] + 1] == "```"
    quick = docs_text.section(text(), H_QUICK)
    assert "install.sh | sh" not in quick
    # what a piped installer needs: without a terminal it cannot ask whether to install Herdr
    assert "`--yes`" in quick and "terminal" in quick
    assert "the final `sh` of the command at the top of this page" in flat(quick)
    assert "docs/reference/install.md" in quick


def test_the_quick_start_opens_with_what_you_get_and_keeps_its_commands():
    lines = docs_text.section(text(), H_QUICK).splitlines()
    assert "two minutes" not in text() and "minutes" not in text()          # no duration: nothing in the code states one
    assert lines[0] == H_QUICK and lines[1] == "" and lines[2] == "What you get, step by step:"
    mask = docs_text.fence_mask(lines)
    assert [line for n, line in enumerate(lines) if line.startswith("#") and not mask[n]] == [H_QUICK]    # no subheading
    quick = "\n".join(lines)
    for command in ("hk add", "hk open", "hk status", "hk doctor", "hk update", "hk uninstall"):
        assert f"`{command}" in quick, command


VERIFY_WORDS = ("latest release tag", "does not check a signature", "SHA256SUMS", "require_signature", "[release]",
                "docs/reference/install.md#verifying-a-release")
CLAIMS_VERIFIED = re.compile(r"\b(verified|signed|checked against)\b")


def test_the_quick_start_says_what_is_verified_where_and_the_code_and_the_page_it_links_agree():
    quick = flat(docs_text.section(text(), H_QUICK))
    for word in VERIFY_WORDS:
        assert word in quick, word
    # the sentence about the curl line does not claim that the line itself is verified
    sentence = next(s for s in re.split(r"(?<=[.])\s+", quick) if "latest release tag" in s)
    assert not CLAIMS_VERIFIED.search(sentence), sentence
    assert "an install from a release archive" in quick.lower()
    # what the sentence relies on, in the code: the installer checks out the newest v* tag; the archive install compares the
    # archive with its SHA256SUMS and `require_signature` is the policy of the [release] table
    installer = (ROOT / "install.sh").read_text(encoding="utf-8")
    assert "tag -l 'v*' --sort=-v:refname" in installer and 'checkout --quiet --detach "$tag"' in installer
    from herdr_kit import release
    source = Path(release.__file__).read_text(encoding="utf-8")
    assert "SUMS" in source and "require_signature" in source
    # and in the page the sentence links to: the checksum file, the policy key and the heading the link names
    page = docs_text.body("install.md")
    for word in ("SHA256SUMS", "require_signature", "[release]", "### Verifying a release"):
        assert word in page, word
    # positive control: a sentence that calls the curl line verified is seen
    assert CLAIMS_VERIFIED.search("The one-line install is verified at the latest release tag.")


# --- why --------------------------------------------------------------------------------------------------------------------

def bullets(lines: list[str]) -> list[str]:
    """Each top-level `- ` bullet with its indented continuation lines joined into one string."""
    found: list[str] = []
    for line in lines:
        if line.startswith("- "):
            found.append(line[2:])
        elif found and line.startswith("  ") and line.strip():
            found[-1] += " " + line.strip()
    return found


def bullet_problems(bullet: str, subs: set[str]) -> list[str]:
    """What is wrong with the proof of one bullet of the proofs page: no `Proof:`, no existing path, no `hk <sub>` that exists."""
    if "Proof:" not in bullet:
        return ["no Proof:"]
    proof = bullet.split("Proof:", 1)[1]
    tokens = CODE.findall(proof)
    paths = [t for t in tokens if PATH_TOKEN.match(t)]
    commands = [HK_TOKEN.match(t) for t in tokens if HK_TOKEN.match(t)]
    problems = [f"{p} does not exist" for p in paths if not (ROOT / p).exists()]
    if not paths:
        problems.append("no path in the proof")
    if not commands:
        problems.append("no hk command in the proof")
    problems += [f"hk {m.group(1)} is not a subcommand" for m in commands if m.group(1) not in subs]
    return problems


def proofs_text() -> str:
    return docs_text.body(PROOFS)


def proof_bullets() -> list[str]:
    return bullets(docs_text.section(proofs_text(), H_PROOFS).splitlines()[1:])


def title_of(bullet: str) -> str:
    m = re.match(r"\*\*([^*]+)\*\*", bullet)
    assert m, f"a bullet without a bold title: {bullet[:60]!r}"
    return m.group(1)


PROOFS_CLAIM = "Every claim links to the code and tests that prove it: [What each claim rests on](docs/reference/proofs.md)."


def test_why_has_four_to_six_benefits_each_with_a_bold_title_and_no_proof_lines():
    found = bullets(body_lines(H_WHY))
    assert 4 <= len(found) <= 6, len(found)
    titles = [title_of(b) for b in found]
    assert len(set(titles)) == len(titles)
    why = "\n".join(body_lines(H_WHY))
    assert "Proof:" not in text() and "Proof:" not in why
    # a benefit, not a file listing: no path of the repository in backticks
    assert [t for t in CODE.findall(why) if PATH_TOKEN.match(t)] == []
    # each item is short: a title and one or two sentences
    for b in found:
        body = b.split("**", 2)[2]
        assert len(body) <= 520 and len(re.findall(r"[.!?](?:\s|$)", body)) <= 2, b
    assert [line for line in why.splitlines() if line.strip()][-1] == PROOFS_CLAIM


def test_the_proofs_page_has_one_proof_per_title_of_the_readme_in_the_same_order(subcommands):
    found = proof_bullets()
    assert [title_of(b) for b in found] == [title_of(b) for b in bullets(body_lines(H_WHY))]
    for bullet in found:
        assert bullet.count("Proof:") == 1, bullet
        assert bullet_problems(bullet, subcommands) == [], bullet
    # the long form says at least what the short one does
    for long_form, short in zip(found, bullets(body_lines(H_WHY)), strict=True):
        assert len(long_form) >= len(short), title_of(short)


def test_the_proofs_page_keeps_the_facts_of_the_long_bullets():
    said = flat(" ".join(proof_bullets()))
    for fact in ("`--wake`", "`UserPromptSubmit` hook", "A status line such as \"PR 12 merged at 14:05\"",
                 "`[features] hq = true`", "`hk map`", "`hk process`", "`hk improve`", "does not answer permission dialogs",
                 "`hk spawn-policy hook`", "`enforce`", "`hk spawn-policy report`", "`hk spawn-policy outcomes`",
                 "never rewrites a spawn", "its own failure never blocks one",
                 "`hk compact watchdog`", "`SessionStart` hook", "does not re-create them", "dry-run mode", "`dry_run = false`",
                 "`hk review scope`", "`judge` agent", "GO, NO-GO or NEED-MORE",
                 "pins every recommended Herdr plugin to a `ref`", "`[features] auto_update`", "`auto_update = false`",
                 "`hk update --check` only checks"):
        assert fact in said, fact


def test_the_proof_checker_reports_what_is_wrong(subcommands):
    good = "**A.** It does x. Proof: `lib/herdr_kit/inbox.py`, `hk inbox`."
    assert bullet_problems(good, subcommands) == []
    assert bullet_problems("**A.** It does x. Proof: `lib/herdr_kit/nope.py`, `hk inbox`.", subcommands) == [
        "lib/herdr_kit/nope.py does not exist"]
    assert bullet_problems("**A.** x. Proof: `lib/herdr_kit/inbox.py`, `hk nope-sub`.", subcommands) == [
        "hk nope-sub is not a subcommand"]
    assert bullet_problems("**A.** x. Proof: `lib/herdr_kit/inbox.py`.", subcommands) == ["no hk command in the proof"]
    assert bullet_problems("**A.** x. Proof: `hk inbox`.", subcommands) == ["no path in the proof"]
    assert bullet_problems("**A.** x.", subcommands) == ["no Proof:"]
    # the titles of the two pages must agree: a renamed title or a second Proof: line is seen
    found = proof_bullets()
    assert [title_of(b) for b in [found[0].replace("**", "**x", 1), *found[1:]]] != [title_of(b) for b in found]
    assert (found[0] + " Proof: `hk inbox`").count("Proof:") == 2


def test_the_spawn_policy_item_says_enforce_refuses_only_the_listed_agents_as_the_code_does():
    from herdr_kit import config
    default = config.spawn_policy_defaults()
    assert default["mode"] == "log" and default["enforce_agents"] == []          # by default nothing is refused
    item = next(b for b in bullets(body_lines(H_WHY)) if b.startswith("**Subagents on the model you chose."))
    assert "in `enforce` mode, refuses the spawns of the agents you list in `enforce_agents` that break it" in item, item
    assert "refuses the spawns that break it" not in item
    assert "never rewrites a spawn" in " ".join(proof_bullets()) and "listed agents' spawns" in flat(" ".join(proof_bullets()))
    spawnpolicy_source = (ROOT / "lib" / "herdr_kit" / "spawnpolicy.py").read_text(encoding="utf-8")
    assert 'policy["mode"] == "enforce"' in spawnpolicy_source and 'policy["enforce_agents"]' in spawnpolicy_source


def test_the_why_items_keep_the_caveats_a_visitor_needs_and_the_rest_is_on_the_proofs_page():
    why = flat(" ".join(body_lines(H_WHY)))
    for kept in ("It starts in dry-run mode: it only logs what it would do until you set `dry_run = false`",
                 "Auto-update is on by default for an install made by the installer (about once a day); set `auto_update = false` "
                 "under `[features]` to stop it"):
        assert kept in why, kept
    proofs = flat(" ".join(proof_bullets()))
    for dropped in ("`UserPromptSubmit` hook", "`SessionStart` hook", "does not re-create them", "never rewrites a spawn",
                    "its own failure never blocks one", "dry-run mode", "`dry_run = false`", "on by default", "`auto_update = false`"):
        assert dropped in proofs, dropped


def test_who_it_is_for_and_the_first_table_cell_do_not_promise_a_started_agent(subcommands):
    page = text()
    who = flat(" ".join(body_lines(H_WHO)))
    assert "with its workspace set up and kept in line from one file, and its agent started with the session if you list the project in `autostart`" in who
    assert "with its agent started" not in who
    assert "(OpenCode, Cursor and others start in their pane too)" in who and "work too" not in who
    row = next(r for r in table_rows(body_lines(H_TABLE)) if r[3] == "`hk open`")
    assert row[0] == "Workspaces per project (agents: `hk start` or `autostart`)" and row[1:3] == ["Core", "on"] and row[4] == "Herdr"
    assert "Workspaces and agents per project" not in page
    then = next(line for line in page.splitlines() if line.startswith("Then `hk add` and `hk open`"))
    assert "[Herdr](https://herdr.dev), the terminal multiplexer for coding agents," in then, then
    assert "start" in subcommands


def test_the_hq_item_says_the_behaviour_comes_from_the_agents_written_instructions():
    """No code enforces what HQ does with a task or a dialog: it is what templates/hq/AGENTS.md tells the agent."""
    item = flat(next(b for b in bullets(body_lines(H_WHY)) if b.startswith("**A coordinator that splits the work.")))
    assert "starts an HQ agent whose written instructions tell it to split a task across the project agents instead of editing their code, " \
           "and to show you permission dialogs instead of answering them" in item, item
    assert len(re.findall(r"[.!?](?:\s|$)", item.split("**", 2)[2])) <= 2
    template = flat((ROOT / "templates" / "hq" / "AGENTS.md").read_text(encoding="utf-8")).lower()
    assert "permission" in template and "edit" in template             # the instructions the sentence points at exist


def test_the_cron_caveat_is_on_the_proofs_page():
    """The landing page no longer carries the cron hook sentence; the proofs page keeps it whole."""
    proofs = flat(" ".join(proof_bullets()))
    assert "`hk crons hook` (a `SessionStart` hook that has to be registered in the profile) reminds the agent" in proofs
    assert re.search(r"(reminds|reminder)", proofs) and "does not re-create them, the agent does" in proofs


# --- the table --------------------------------------------------------------------------------------------------------------

def table_rows(lines: list[str]) -> list[list[str]]:
    rows = [[c.strip() for c in line.strip().strip("|").split("|")] for line in lines if line.startswith("|")]
    return [r for r in rows[2:]]       # the header and the separator


def row_problems(row: list[str], keys: set[str], subs: set[str]) -> list[str]:
    problems = []
    if len(row) != 5:
        return [f"{len(row)} cells"]
    if row[1] not in ("Core", "Extra"):
        problems.append(f"{row[0]}: {row[1]!r} is not Core or Extra")
    tokens = CODE.findall(row[3])
    if not tokens:
        problems.append(f"{row[0]}: no switch or command")
    for token in tokens:
        key = re.match(r"^\[{1,2}(\w+)\]{1,2}(?: (\w+))?(?: = .*)?$", token)
        sub = HK_TOKEN.match(token)
        if key:
            dotted = ".".join(p for p in key.groups() if p)
            if not key_is_known(dotted, keys):
                problems.append(f"{token}: not a key of `hk config keys`")
        elif sub:
            if sub.group(1) not in subs:
                problems.append(f"{token}: not a subcommand")
        else:
            problems.append(f"{token}: neither a [section] key nor an hk command")
    return problems


def shown(value: object) -> str:
    """How the Default column writes a default of the code: on, off, or the word itself (`auto`)."""
    return {True: "on", False: "off"}.get(value, str(value)) if isinstance(value, bool) else str(value)


def default_problems(row: list[str], defaults: dict[str, object]) -> list[str]:
    """What is wrong with the Default cell of a row: a switch that is a key with a default in the code must show that default
    (the cell starts with it); a row without such a key is `on` when it is core and `off` when it is an extra (a hook, a file
    or a service has to be set up first)."""
    cell = row[2]
    for token in CODE.findall(row[3]):
        key = re.match(r"^\[{1,2}(\w+)\]{1,2}(?: (\w+))?(?: = .*)?$", token)
        dotted = ".".join(p for p in key.groups() if p) if key else ""
        if dotted in defaults:
            want = shown(defaults[dotted])
            return [] if cell == want or cell.startswith(want + " ") else [f"{row[0]}: Default {cell!r}, the code says {want!r}"]
    want = "on" if row[1] == "Core" else "off"
    return [] if cell == want else [f"{row[0]}: Default {cell!r}, {row[1]} without a default key is {want!r}"]


def test_the_table_names_real_switches(subcommands, config_keys):
    lines = body_lines(H_TABLE)
    assert lines[next(i for i, line in enumerate(lines) if line.startswith("|"))].split("|")[1:6] == [
        " Feature ", " Core or extra ", " Default ", " Switch or command ", " Needs "]
    rows = table_rows(lines)
    assert len(rows) >= 12
    for row in rows:
        assert row_problems(row, config_keys, subcommands) == [], row
    assert {r[1] for r in rows} == {"Core", "Extra"}


def test_the_row_checker_reports_what_is_wrong(subcommands, config_keys):
    ok = ["Compact", "Extra", "off", "`[compact] enabled`", "a service"]
    assert row_problems(ok, config_keys, subcommands) == []
    assert row_problems(["x", "Extra", "off", "`[nope] key`", "-"], config_keys, subcommands) == [
        "[nope] key: not a key of `hk config keys`"]
    assert row_problems(["x", "Extra", "off", "`hk nope-sub`", "-"], config_keys, subcommands) == ["hk nope-sub: not a subcommand"]
    assert row_problems(["x", "Maybe", "on", "`hk open`", "-"], config_keys, subcommands) == ["x: 'Maybe' is not Core or Extra"]
    assert row_problems(["x", "Core", "on", "none", "-"], config_keys, subcommands) == ["x: no switch or command"]
    assert row_problems(["x", "Core", "`hk open`", "-"], config_keys, subcommands) == ["4 cells"]


def test_every_default_of_the_table_is_the_default_of_the_code(subcommands, config_keys, defaults):
    rows = table_rows(body_lines(H_TABLE))
    for row in rows:
        assert default_problems(row, defaults) == [], row
    by_name = {r[0]: r[2] for r in rows}
    # the two extras that are on for a fresh install are the ones the page must not hide
    assert by_name["Auto-update"] == "on" and by_name["Notifications"] == "on"
    assert by_name["Compact daemon"] == "off" and by_name["HQ coordinator"] == "off"
    assert by_name["CI status in the sidebar"].startswith("auto")
    assert {r[2] for r in rows} >= {"on", "off"}


def test_the_default_checker_reports_a_wrong_cell(defaults):
    auto = ["Auto-update", "Extra", "on", "`[features] auto_update`", "-"]
    assert default_problems(auto, defaults) == []
    assert default_problems([*auto[:2], "off", *auto[3:]], defaults) == [
        "Auto-update: Default 'off', the code says 'on'"]
    assert default_problems(["Compact daemon", "Extra", "on", "`[compact] enabled`", "-"], defaults) == [
        "Compact daemon: Default 'on', the code says 'off'"]
    assert default_problems(["CI", "Extra", "on", "`[features] ci_status`", "-"], defaults) == [
        "CI: Default 'on', the code says 'auto'"]
    assert default_problems(["CI", "Extra", "auto (on when `gh` is found)", "`[features] ci_status`", "-"], defaults) == []
    assert default_problems(["Inbox", "Extra", "on", "`hk inbox`", "-"], defaults) == [
        "Inbox: Default 'on', Extra without a default key is 'off'"]
    assert default_problems(["Doctor", "Core", "off", "`hk doctor`", "-"], defaults) == [
        "Doctor: Default 'off', Core without a default key is 'on'"]


# --- what the page must not leave out ---------------------------------------------------------------------------------------

def test_the_page_says_that_updates_and_notifications_are_on_and_how_to_stop_them():
    why = " ".join(body_lines(H_WHY))
    plugins = next(b for b in bullets(body_lines(H_WHY)) if b.startswith("**Plugins pinned to a version"))
    assert re.search(r"on by default", plugins) and "about once a day" in plugins, plugins
    assert "installs new code on its own" in flat(" ".join(proof_bullets()))       # the long form says what auto-update does
    assert "`auto_update = false`" in plugins and "[features]" in plugins, plugins
    assert "tested versions" not in why                     # the proof shows a pinned `ref`, not a test of the version
    note = " ".join(docs_text.section(text(), H_TABLE).split())
    assert "on by default" in note and "`auto_update = false`" in note and "`notifications = false`" in note, note


def test_the_levels_sentence_is_true_to_doctor():
    from herdr_kit import doctor
    sentence = " ".join(docs_text.section(text(), H_TABLE).split())
    names = sorted(doctor.LEVELS)
    reachable = {doctor.level({i: {"state": "ok"} for i in ids}, None)[0]
                 for ids in ({"python", "herdr", "config", "herdr_plugin", "compact", "context_records"}, set())}
    assert reachable == {"P3", "P0"}, reachable           # doctor reaches P0 to P3 and no further
    assert names == ["P0", "P1", "P2", "P3", "P4", "P5"]
    for level in ("P0", "P1", "P2", "P3"):
        assert level in sentence, level
    assert re.search(r"P4 and P5 are (listed )?in the table of levels", sentence), sentence
    assert "cannot detect" in sentence or "does not detect" in sentence, sentence
    assert "to P2" not in sentence                          # the old sentence stopped at P2


def test_the_inbox_and_cron_bullets_say_their_hook_has_to_be_registered():
    found = {b.split("**")[1]: b for b in bullets(body_lines(H_WHY))}
    inbox = found["Agents that tell each other what happened."]
    assert "needs one hook in the profile" in inbox, inbox         # the landing page says that a hook is needed ...
    proofs = {title_of(b): b for b in proof_bullets()}             # ... the proofs page names the hooks
    assert "`UserPromptSubmit` hook" in proofs["Agents that tell each other what happened."]
    assert "registered" in proofs["Agents that tell each other what happened."]
    cron = proofs["Long sessions that keep going."]
    assert "`SessionStart` hook" in cron and "registered" in cron, cron


def test_the_demo_paragraph_says_it_needs_no_herdr_and_no_network():
    lines = text().splitlines()
    after = " ".join(lines[lines.index("<!-- demo:end -->") + 1:][:6])
    assert "docs/demo/render_svg.py" in after            # the picture is drawn from the same output
    assert "needs no Herdr and no network" in after      # tests/test_demo.py runs it with a PATH that has neither


# --- links and notices ------------------------------------------------------------------------------------------------------

def test_links_resolve_and_the_reference_index_is_linked():
    checked, dangling = scan_links(ROOT, [README_PATH])
    assert dangling == []
    assert checked >= 12, checked
    assert "(docs/reference/README.md)" in text()


def links_note() -> str:
    """The note of docs/reference/install.md about the links of the README and of the pages (the paragraph that used to be in
    the README's Documentation section)."""
    return flat(docs_text.section(docs_text.body("install.md"), "### Links in these pages"))


def images_outside_the_archive(page: str, note: str) -> list[str]:
    """The relative image targets of `page` that a release archive does not ship and that `note` does not name (in backticks)."""
    from herdr_kit import release
    targets = [t for _alt, t in IMAGE.findall(page) if not t.startswith(("http://", "https://"))]
    return sorted({t for t in targets if not release.shipped(t) and f"`{t}`" not in note})


def test_the_page_says_what_an_archive_install_carries():
    """The README links to repository files; which of them an archive install does not carry is said on the install page."""
    docs = docs_text.section(text(), H_DOCS)
    assert "These links are for" not in text() and "do not resolve there" not in text()      # the paragraph left the README
    note = links_note()
    assert re.search(r"archive[^.]*`docs/reference/`", note), note
    assert "only" in note and "These links are for a checkout of the repository" in note
    # what is outside the archive is named, file by file, and is exactly what release.py leaves out
    from herdr_kit import release
    link_targets = re.findall(r"\]\(([^)#]+)", docs)
    outside = sorted({t for t in link_targets if not release.shipped(t)})
    assert outside == ["CONTRIBUTING.md", "docs/change-classes.md", "docs/context-records.md", "docs/i18n.md", "docs/releases.md"], outside
    for target in outside:
        assert f"`{target}`" in note, target
    assert "CHANGELOG.md" not in note, note       # the archive carries it
    # the picture of the README is outside the archive too, and so is every other relative image the README shows
    assert "docs/demo/demo.svg" in note, note
    assert images_outside_the_archive(text(), note) == []
    assert images_outside_the_archive(text() + "\n![x](docs/other/x.svg)\n", note) == ["docs/other/x.svg"]      # positive control
    assert images_outside_the_archive(text() + "\n![x](docs/reference/x.svg)\n", note) == []                    # shipped: no mention needed
    assert images_outside_the_archive(text() + "\n![x](https://example.org/x.svg)\n", note) == []               # a URL is not a file


def test_the_disclaimers_are_kept():
    """The reference closes with two notices. The README keeps the one that is a statement of independence from Herdr, Inc. and
    Anthropic PBC; the sentence that the project is a personal project of its author stays in docs/reference/development.md."""
    tail = DEVELOPMENT.read_text(encoding="utf-8").rsplit("\n---\n", 1)[1].strip()
    notices = [p.replace("\n", " ") for p in tail.split("\n\n")]
    assert len(notices) == 2, notices
    personal, independence = notices
    assert "personal project" in personal and "not affiliated with" in independence
    assert independence in flat(text())
    assert "personal project" not in text() and personal not in flat(text())
    assert "Herdr, Inc." in text() and "Anthropic PBC" in text()
