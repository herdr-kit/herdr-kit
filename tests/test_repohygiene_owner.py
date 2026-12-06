# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""repo-hygiene: which agent owns a repository."""
from herdr_kit import config, repohygiene as rh


def cfg_with(owners=(), projects=()):
    cfg = config.Config.__new__(config.Config)
    cfg.repo_hygiene = {**config.repo_hygiene_defaults(), "owners": list(owners)}
    cfg.projects = list(projects)
    return cfg


def project(name, path, agents):
    return config.Project(name=name, path=path, agents=agents, agent="claude", agent_args=[])


def test_the_first_matching_pattern_wins_over_a_later_one_and_over_an_origin():
    cfg = cfg_with([{"repo": "acme/widgets", "agent": "agent-a"}, {"repo": "acme/*", "agent": "agent-b"}])
    assert rh.owner_of(cfg, "acme/widgets", {"acme/widgets": "agent-c"}) == "agent-a"
    assert rh.owner_of(cfg, "acme/gadgets", {}) == "agent-b"


def test_the_origin_is_used_when_no_pattern_matches():
    cfg = cfg_with([{"repo": "other/*", "agent": "agent-b"}])
    assert rh.owner_of(cfg, "acme/widgets", {"acme/widgets": "agent-c"}) == "agent-c"


def test_nobody_when_neither_matches():
    assert rh.owner_of(cfg_with([{"repo": "other/*", "agent": "agent-b"}]), "acme/widgets", {}) is None


def test_project_origins_reads_both_url_forms_and_takes_the_first_agent(tmp_path):
    urls = {"/p/a": "git@github.com:acme/widgets.git", "/p/b": "https://github.com/acme/gadgets.git",
            "/p/c": "https://github.com/acme/gizmos", "/p/d": "ssh://git@github.com/acme/doohickeys.git"}
    cfg = cfg_with(projects=[project("a", "/p/a", ["Agent-A", "Second"]), project("b", "/p/b", ["agent-b"]),
                             project("c", "/p/c", ["agent-c"]), project("d", "/p/d", ["agent-d"])])
    assert rh.project_origins(cfg, remote=urls.get) == {
        "acme/widgets": "agent-a", "acme/gadgets": "agent-b", "acme/gizmos": "agent-c", "acme/doohickeys": "agent-d"}


def test_a_folder_that_is_not_a_repo_or_has_no_agent_is_skipped():
    cfg = cfg_with(projects=[project("a", "/p/a", ["agent-a"]), project("b", "/p/b", [])])
    assert rh.project_origins(cfg, remote=lambda path: None if path == "/p/a" else "git@github.com:acme/b.git") == {}


def test_the_first_project_of_a_repo_wins():
    cfg = cfg_with(projects=[project("a", "/p/a", ["agent-a"]), project("b", "/p/b", ["agent-b"])])
    assert rh.project_origins(cfg, remote=lambda path: "git@github.com:acme/widgets.git") == {"acme/widgets": "agent-a"}


def test_the_default_remote_reads_origin_of_a_real_repo(tmp_path):
    import subprocess
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "remote", "add", "origin", "git@github.com:acme/widgets.git"], check=True)
    assert rh.git_origin(str(tmp_path)) == "git@github.com:acme/widgets.git"
    assert rh.git_origin(str(tmp_path / "missing")) is None
