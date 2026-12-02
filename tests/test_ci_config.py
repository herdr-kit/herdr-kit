# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""What ci.yml runs: the shellcheck step names every shell script of scripts/, gitleaks has a pinned version, both tools
are installed from the checksums of mise.lock, ruff also lints the scripts under docs/, the contributor page names the
commands CI runs, and no workflow uses an action that runs on Node 20.
These read the repository's own files, so they run in the public tree too."""

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
CI_YML = WORKFLOWS / "ci.yml"
MISE_TOML = ROOT / ".mise.toml"
MISE_LOCK = ROOT / "mise.lock"


def test_ci_shellchecks_every_shell_script_of_scripts():
    lines = [line for line in CI_YML.read_text().splitlines() if "-- shellcheck " in line]
    assert len(lines) == 1, lines
    named = lines[0].split()
    for script in sorted((ROOT / "scripts").glob("*.sh")):
        assert f"scripts/{script.name}" in named, f"{script.name} is not shellchecked in ci.yml"


def lints_the_docs_scripts(ci, page):
    """The ci.yml text and the contributor page both run ruff over lib, tests and docs."""
    return (re.search(r"^\s*- run: ruff check lib tests docs$", ci, re.M) is not None
            and re.search(r"^ruff check lib tests docs$", page, re.M) is not None)


def test_ci_lints_the_docs_scripts():
    ci = CI_YML.read_text()
    page = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    assert lints_the_docs_scripts(ci, page)
    # controls: either file without docs/ fails
    for old_ci, old_page in ((ci.replace("ruff check lib tests docs", "ruff check lib tests"), page),
                             (ci, page.replace("ruff check lib tests docs", "ruff check lib tests"))):
        assert (old_ci, old_page) != (ci, page) and not lints_the_docs_scripts(old_ci, old_page)


def test_every_page_that_names_the_lint_command_names_the_same_one():
    for name in ("CONTRIBUTING.md", "CLAUDE.md", "docs/reference/development.md"):
        page = (ROOT / name).read_text(encoding="utf-8")
        commands = [command.split() for command in re.findall(r"^ruff check[^&\n]*", page, re.M)]
        assert commands == [["ruff", "check", "lib", "tests", "docs"]], name


# The first major of each of these actions that runs on Node 24.
NODE_24_MAJOR = {"actions/checkout": 5, "actions/setup-python": 6}


def node_20_uses(text):
    """The `uses:` lines of a workflow text that pin checkout or setup-python below its first Node 24 major, read from
    the version comment of the pin; a line with no readable version counts too."""
    found = []
    for line in text.splitlines():
        m = re.match(r"^\s*(?:-\s+)?uses:\s*([^@\s]+)@\S+(.*)$", line)
        if not m or m.group(1) not in NODE_24_MAJOR:
            continue
        version = re.search(r"#\s*v(\d+)", m.group(2))
        if version is None or int(version.group(1)) < NODE_24_MAJOR[m.group(1)]:
            found.append(line.strip())
    return found


def test_no_workflow_uses_a_node_20_action():
    texts = {path.name: path.read_text(encoding="utf-8") for path in sorted(WORKFLOWS.glob("*.y*ml"))}
    assert {name: node_20_uses(text) for name, text in texts.items() if node_20_uses(text)} == {}
    # positive controls: these files use both actions, and the check refuses the major below and a pin with no version
    for action, major in NODE_24_MAJOR.items():
        assert any(f"uses: {action}@" in text for text in texts.values()), action
        pin = f"      - uses: {action}@{'0' * 40}"
        assert node_20_uses(f"{pin} # v{major - 1}.9.9") and node_20_uses(pin)
        assert not node_20_uses(f"{pin} # v{major}.0.0")


def test_ci_runs_gitleaks_with_a_pinned_version():
    assert re.search(r'^gitleaks = "8\.30\.1"$', MISE_TOML.read_text(), re.M)
    ci = CI_YML.read_text()
    assert re.search(r"^\s*install_args: shellcheck gitleaks$", ci, re.M)
    assert "mise exec gitleaks -- gitleaks dir . --no-banner --redact" in ci


def gitleaks_command(ci):
    """The gitleaks command the `gitleaks` step of a ci.yml text runs, without the `mise exec gitleaks --` wrapper."""
    m = re.search(r"^\s*run: mise exec gitleaks -- (gitleaks .*?)\s*$", ci, re.M)
    assert m, "ci.yml has no gitleaks step"
    return m.group(1)


def page_names_the_gitleaks_command(page, ci):
    """`page` names, in backticks, the gitleaks command that the `gitleaks` step of the ci.yml text `ci` runs."""
    return f"`{gitleaks_command(ci)}`" in page


def test_contributing_names_the_gitleaks_command_ci_runs():
    ci = CI_YML.read_text()
    assert gitleaks_command(ci) == "gitleaks dir . --no-banner --redact"
    text = " ".join((ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8").split())
    assert page_names_the_gitleaks_command(text, ci) and "`.gitleaks.toml`" in text
    # positive control: the same check over a ci.yml that runs another command fails
    changed = ci.replace(gitleaks_command(ci), "gitleaks dir . --no-banner")
    assert changed != ci and not page_names_the_gitleaks_command(text, changed)


def installs_from_the_hashed_file(ci):
    """The ci.yml text installs the test tools from the hashed requirements file and has no bare `pip install pytest ruff`."""
    return (re.search(r"^\s*- run: pip install --require-hashes -r \.github/ci-requirements\.txt$", ci, re.M) is not None
            and re.search(r"^\s*- run: pip install pytest ruff\s*$", ci, re.M) is None)


def test_ci_installs_from_the_hashed_file():
    ci = CI_YML.read_text()
    assert installs_from_the_hashed_file(ci)
    assert (ROOT / ".github" / "ci-requirements.txt").is_file()
    # control: the old line, with no version and no hash, is refused
    old = ci.replace("pip install --require-hashes -r .github/ci-requirements.txt", "pip install pytest ruff")
    assert old != ci and not installs_from_the_hashed_file(old)


# The mise binary the CI step installs, and the sha256 of its Linux x64 file from the SHASUMS256.txt of that release.
MISE_SHA256 = {
    "2026.11.14": "6fa596291e9758106f761fea4f8e7fac6c3e7ff4714d5c0b9a76e16068db14f6",
    "2026.10.1": "31e6859cf639ed4594906da3fcd0fe2055e9daddae75e9786dbe50b3fb3c0f4a",
}
CURRENT_MISE = "2026.11.14"


def mise_step(ci):
    """The text of the jdx/mise-action step of a ci.yml text, up to the next step."""
    lines = ci.splitlines()
    start = next((i for i, line in enumerate(lines) if "- uses: jdx/mise-action@" in line), None)
    assert start is not None, "ci.yml has no jdx/mise-action step"
    indent = len(lines[start]) - len(lines[start].lstrip())
    step = [lines[start]]
    for line in lines[start + 1:]:
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            break
        step.append(line)
    return "\n".join(step)


def mise_step_is_locked(ci):
    """The mise step runs with MISE_LOCKED=1 and installs the mise version CURRENT_MISE, whose Linux x64 sha256 is the one named."""
    step = mise_step(ci)
    version = re.search(r'^\s*version: "([0-9.]+)"$', step, re.M)
    sha = re.search(r"^\s*sha256: .*'([0-9a-f]{64})'", step, re.M)
    return (re.search(r'^\s*MISE_LOCKED: "1"$', step, re.M) is not None
            and version is not None and sha is not None
            and version.group(1) == CURRENT_MISE
            and sha.group(1) == MISE_SHA256[version.group(1)])


def test_mise_lock_pins_both_tools_with_checksums():
    lock = tomllib.loads(MISE_LOCK.read_text(encoding="utf-8"))
    pins = dict(re.findall(r'^(shellcheck|gitleaks) = "([0-9.]+)"$', MISE_TOML.read_text(), re.M))
    assert set(pins) == {"shellcheck", "gitleaks"}
    for tool, version in pins.items():
        entries = lock["tools"][tool]
        assert [e["version"] for e in entries] == [version], tool
        # mise writes a platform as a table named "platforms.<os>-<arch>"
        platforms = {k.removeprefix("platforms."): v for k, v in entries[0].items() if k.startswith("platforms.")}
        assert {"linux-x64", "linux-arm64", "macos-arm64"} <= set(platforms), (tool, sorted(platforms))
        for name, entry in platforms.items():
            assert re.fullmatch(r"sha256:[0-9a-f]{64}", entry.get("checksum", "")), (tool, name)
            assert entry.get("url", "").startswith("https://"), (tool, name)


def test_ci_runs_mise_locked():
    ci = CI_YML.read_text()
    assert mise_step_is_locked(ci)
    # controls: the old mise version with its own sha, the new version with the old sha, and no MISE_LOCKED all fail
    old = ci.replace(CURRENT_MISE, "2026.10.1").replace(MISE_SHA256[CURRENT_MISE], MISE_SHA256["2026.10.1"])
    assert old != ci and not mise_step_is_locked(old)
    mixed = ci.replace(MISE_SHA256[CURRENT_MISE], MISE_SHA256["2026.10.1"])
    assert mixed != ci and not mise_step_is_locked(mixed)
    unlocked = ci.replace('MISE_LOCKED: "1"', 'MISE_LOCKED: "0"')
    assert unlocked != ci and not mise_step_is_locked(unlocked)
