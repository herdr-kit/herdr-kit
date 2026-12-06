# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""GitHub Actions workflows pin every third-party action to a full commit sha, with the release it is in a
comment (`uses: owner/repo@<40 hex> # vX.Y.Z`), so a moved tag cannot change what CI or a release runs.
Offline: reads the workflow files only."""
import re
from pathlib import Path

import pytest
from test_release import without_comments

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
USES = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S+)(.*)$")
PINNED = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}$")
VERSION_COMMENT = re.compile(r"^\s+#\s+v\d+(?:\.\d+){1,2}\s*$")


def uses_lines():
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            m = USES.match(line)
            if m:
                yield f"{path.name}:{no}", m.group(1), m.group(2)


def test_there_are_workflows_with_actions():
    assert len(list(uses_lines())) >= 5


@pytest.mark.parametrize("where, ref, rest", list(uses_lines()))
def test_every_action_is_pinned_to_a_commit_with_its_version(where, ref, rest):
    if ref.startswith("./"):
        return                                    # an action in this repository
    assert PINNED.match(ref), f"{where}: {ref} is not pinned to a full commit sha"
    assert VERSION_COMMENT.match(rest), f"{where}: {ref} needs the release as a comment, e.g. '# v7.0.1'"


@pytest.mark.parametrize("line, ok", [
    ("      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1", True),
    ("      - uses: actions/checkout@v7", False),
    ("      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1", False),
    ("      - uses: actions/checkout@3d3c42e5 # v7.0.1", False),
])
def test_the_check_itself(line, ok):
    m = USES.match(line)
    assert bool(m and PINNED.match(m.group(1)) and VERSION_COMMENT.match(m.group(2))) is ok


CI = WORKFLOWS / "ci.yml"


def test_ci_cancels_superseded_pr_runs_and_keeps_the_required_check_names():
    """Branch protection requires `test (3.11)` and `test (3.13)`, which the matrix keeps beside 3.14 and 3.15; a
    newer push to a pull request cancels the older run."""
    text = CI.read_text(encoding="utf-8")
    assert 'python: ["3.11", "3.13", "3.14", "3.15"]' in text
    assert "name: test (${{ matrix.python }})" in text
    assert "cancel-in-progress: ${{ github.event_name == 'pull_request' }}" in text
    assert "group: ci-${{ github.event_name == 'pull_request' && github.ref || github.sha }}" in text


RUNS_ON = re.compile(r"^\s*runs-on:\s*(.+?)\s*$")


@pytest.mark.parametrize("path", sorted(WORKFLOWS.glob("*.y*ml")), ids=lambda p: p.name)
def test_no_job_uses_a_hosted_runner_unless_no_runner_variable_is_set(path):
    """Hosted minutes are a shared quota: each job runs on the label in CI_RUNNER (a hosted runner when it is
    empty). Release signing runs only on CI_DEPLOY_RUNNER or the `deploy-isolated` label, never on the
    pull-request pool. No job asks for macOS: there is no self-hosted Mac and hosted macOS counts ten times."""
    allowed = {
        "${{ vars.CI_RUNNER || 'ubuntu-latest' }}",
        "${{ vars.CI_DEPLOY_RUNNER || 'deploy-isolated' }}",
    }
    found = [m.group(1) for line in path.read_text(encoding="utf-8").splitlines() if (m := RUNS_ON.match(line))]
    assert found, f"{path.name}: no runs-on"
    for value in found:
        assert value in allowed, f"{path.name}: runs-on {value}"


def test_every_ci_job_runs_on_the_pull_request_pool():
    """A job added to ci.yml lands on CI_RUNNER, the pool branch protection waits for, and never on macOS."""
    text = CI.read_text(encoding="utf-8")
    jobs = re.split(r"^  ([\w-]+):\n", text.split("\njobs:\n", 1)[1], flags=re.M)
    assert jobs[1::2] == ["test", "e2e", "identity"]
    for name, body in zip(jobs[1::2], jobs[2::2], strict=True):
        assert "    runs-on: ${{ vars.CI_RUNNER || 'ubuntu-latest' }}\n" in body, name
    assert not [line for line in text.lower().splitlines() if "macos" in line and not line.lstrip().startswith("#")]


@pytest.mark.parametrize("path", sorted(WORKFLOWS.glob("*.y*ml")), ids=lambda p: p.name)
def test_workflows_read_only_by_default_and_keep_no_token_in_the_checkout(path):
    """A self-hosted runner keeps its work directory between jobs: a checkout must not leave the job's token in
    .git/config, and a workflow grants write permissions only to the job that needs them."""
    text = path.read_text(encoding="utf-8")
    assert re.search(r"^permissions:\s*(\{\}|\n  contents: read\n(?!  ))", text, re.M), path.name
    for step in steps_of(text, "actions/checkout"):
        assert "persist-credentials: false" in step, step


def test_release_signing_never_falls_back_to_the_pull_request_pool():
    text = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    release = text[text.index("\n  release:\n"):]
    assert "runs-on: ${{ vars.CI_DEPLOY_RUNNER || 'deploy-isolated' }}" in release
    assert "CI_RUNNER ||" not in release.replace("CI_DEPLOY_RUNNER ||", "")


def steps_of(text, uses):
    """The text of each step that uses `uses`, up to the next step or job."""
    lines = text.splitlines()
    for no, line in enumerate(lines):
        if re.match(rf"^\s+- uses: {re.escape(uses)}@", line):
            indent = len(line) - len(line.lstrip())
            end = next((n for n in range(no + 1, len(lines))
                        if lines[n].strip() and len(lines[n]) - len(lines[n].lstrip()) <= indent), len(lines))
            yield "\n".join(lines[no:end])


PER_JOB = "AGENT_TOOLSDIRECTORY: ${{ runner.temp }}/tool"
# A hosted runner is named "GitHub Actions <id>" and the spaces break setup-python's setup.sh, so only a
# self-hosted runner keeps its own directory; a hosted one gets the directory of the job.
PER_RUNNER = ("AGENT_TOOLSDIRECTORY: ${{ runner.environment == 'self-hosted' && "
              "format('{0}/../python-{1}', runner.workspace, runner.name) || format('{0}/tool', runner.temp) }}")


@pytest.mark.parametrize("path", sorted(WORKFLOWS.glob("*.y*ml")), ids=lambda p: p.name)
def test_python_outlives_its_job_only_in_read_only_jobs_with_tools_in_a_job_virtualenv(path):
    """A self-hosted host shares its tool cache between runners and setup-python writes into it unlocked, so
    each job names its own directory. A directory kept per runner (faster) can hold an interpreter left by a job
    of another repository in the same runner group: allowed only where the workflow is read-only, and there
    packages go into a virtualenv of the job. Release workflows always use a Python of the job."""
    text = path.read_text(encoding="utf-8")
    read_only = re.search(r"^permissions:\n  contents: read\n(?!  )", text, re.M) and "\n    permissions:" not in text
    steps = list(steps_of(text, "actions/setup-python"))
    for step in steps:
        assert PER_JOB in step or (PER_RUNNER in step and read_only and path.name != "release.yml"), step
    if any(PER_RUNNER in step for step in steps):
        assert "secrets." not in without_comments(text)
        # Steps sit at six spaces: a job written otherwise would hide its steps from the checks below.
        assert all(list(all_steps(job)) for job in jobs_with_steps(text)), path.name
        every = list(all_steps(text))
        venv = [n for n, s in enumerate(every) if 'python -m venv "$RUNNER_TEMP/venv"' in s]
        assert len(venv) == 1 and 'echo "$RUNNER_TEMP/venv/bin" >> "$GITHUB_PATH"' in every[venv[0]]
        # $GITHUB_PATH takes effect from the next step: an install in the venv's own step would miss the venv.
        installs = [n for n, s in enumerate(every) if INSTALL.search(without_comments(s))]
        assert installs and all(n > venv[0] for n in installs), installs


INSTALL = re.compile(r"\b(pip3?|uv pip|python3? -m pip)\s+install\b")


def all_steps(text):
    """The text of every step of every job, in order (steps sit at six spaces in these workflows)."""
    starts = [m.start() for m in re.finditer(r"^      - ", text, re.M)]
    ends = starts[1:] + [len(text)] if starts else []
    for a, b in zip(starts, ends, strict=True):
        yield re.split(r"^  \S", text[a:b], maxsplit=1, flags=re.M)[0]


@pytest.mark.parametrize("step, installs", [("- run: pip install x", True), ("- run: pip3 install x", True),
                                            ("- run: uv pip install x", True), ("- run: python -m pip install x", True),
                                            ("- run: python3 -m pip install -U x", True), ("- run: pipx list", False)])
def test_every_way_to_install_a_package_counts(step, installs):
    assert bool(INSTALL.search(step)) is installs


def jobs_with_steps(text):
    """The text of every job that has `steps:` (jobs sit at two spaces under `jobs:`)."""
    body = text.split("\njobs:\n", 1)[-1]
    return [job for job in re.split(r"^(?=  \S)", body, flags=re.M) if "\n    steps:" in job]


def test_a_job_indented_otherwise_has_no_steps_for_the_check():
    text = "jobs:\n  a:\n    steps:\n      - run: x\n  b:\n    steps:\n        - run: pip install y\n"
    assert [len(list(all_steps(job))) for job in jobs_with_steps(text)] == [1, 0]


def test_all_steps_splits_steps_and_jobs():
    text = "jobs:\n  a:\n    steps:\n      - uses: x\n      - run: |\n          echo 1\n  b:\n    steps:\n      - run: y\n"
    assert list(all_steps(text)) == ["      - uses: x\n", "      - run: |\n          echo 1\n", "      - run: y\n"]


def test_release_builds_and_signs_on_a_python_of_the_job():
    release = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    steps = list(steps_of(release, "actions/setup-python"))
    assert len(steps) == 2 and all(PER_JOB in step for step in steps)


def test_cosign_comes_from_a_directory_of_the_job():
    release = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    step, = steps_of(release, "sigstore/cosign-installer")
    assert "install-dir: ${{ runner.temp }}/cosign" in step


def test_e2e_builds_an_image_tag_of_its_own_run_and_removes_it():
    text = CI.read_text(encoding="utf-8")
    e2e = text[text.index("\n  e2e:\n"):]
    assert "HERDR_KIT_E2E_IMAGE: herdr-kit-e2e:${{ github.run_id }}-${{ github.run_attempt }}" in e2e
    assert 'docker image rm --force "$HERDR_KIT_E2E_IMAGE"' in e2e
