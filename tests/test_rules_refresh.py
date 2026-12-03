# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Refreshing a repository's rules tree: fetch, accepted PRs, build, report, flip; and `hk rules status`."""
import json
import os
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from herdr_kit import config
from herdr_kit.rules import refresh, tree

T0 = datetime(2026, 10, 27, 22, 0, tzinfo=timezone.utc)


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class Forge:
    """A bare origin with main and refs/pull/<n>/head, and a work clone to make commits in."""

    def __init__(self, tmp_path):
        self.origin = tmp_path / "origin.git"
        git(tmp_path, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.work = tmp_path / "work"
        git(tmp_path, "clone", "-q", str(self.origin), str(self.work))
        self.commit({"CLAUDE.md": "rules v1\n", "src/x.py": "x\n"})
        git(self.work, "push", "-q", "origin", "HEAD:refs/heads/main")
        self.prs = {}

    def commit(self, files):
        for rel, text in files.items():
            p = self.work / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
            git(self.work, "add", rel)
        git(self.work, "commit", "-q", "-m", "c")
        return git(self.work, "rev-parse", "HEAD")

    def push_main(self, files):
        git(self.work, "checkout", "-q", "main")
        sha = self.commit(files)
        git(self.work, "push", "-q", "origin", "HEAD:refs/heads/main")
        return sha

    def pr(self, n, files):
        git(self.work, "checkout", "-q", "-B", f"pr{n}", f"pr{n}" if f"pr{n}" in self.prs else "origin/main")
        sha = self.commit(files)
        git(self.work, "push", "-q", "-f", "origin", f"HEAD:refs/pull/{n}/head")
        git(self.work, "checkout", "-q", "main")
        self.prs[f"pr{n}"] = sha
        self.open = getattr(self, "open", {})
        self.open[n] = (sha, sorted(files))
        return sha

    def gh(self, args):
        assert args[:2] == ["pr", "list"]
        return [{"number": n, "headRefOid": sha, "files": [{"path": f} for f in files]}
                for n, (sha, files) in sorted(getattr(self, "open", {}).items())]


@pytest.fixture
def forge(tmp_path, home):
    return Forge(tmp_path)


@pytest.fixture
def checkout(forge, tmp_path):
    c = tmp_path / "app"
    git(tmp_path, "clone", "-q", str(forge.origin), str(c))
    return c


def setup(write_config, checkout, text_from="accepted"):
    write_config('[[session]]\nname = "one"\nprojects = []\n[[rules.repo]]\n'
                 f'path = "{checkout}"\ntext_from = "{text_from}"\naccepted = "command:accept --strict"\n'
                 'reviewers = ["hq"]\n')
    cfg = config.load(check_paths=False)
    return cfg, cfg.rules[0]


class Accept:
    def __init__(self, ok=()):
        self.ok, self.calls = set(ok), []

    def __call__(self, argv):
        self.calls.append(argv)
        return 0 if argv[-1] in self.ok else 1


def run(cfg, repo, forge, accept, notes=None, now=T0):
    notes = [] if notes is None else notes
    return refresh.refresh(cfg, repo, gh=forge.gh, run_accept=accept, notify=notes.append, now=now,
                           name="own/app")


def test_merged_repo_ignores_prs(forge, checkout, write_config):
    cfg, repo = setup(write_config, checkout, text_from="merged")
    forge.pr(7, {"CLAUDE.md": "rules from 7\n"})

    def no_gh(args):
        raise AssertionError("gh must not be called")
    res = refresh.refresh(cfg, repo, gh=no_gh, run_accept=Accept(), notify=list().append, now=T0, name="own/app")
    assert res["changed"] and res["error"] is None and res["overlays"] == []
    assert (tree.current(repo) / "CLAUDE.md").read_text() == "rules v1\n"


def test_accepted_pr_overlaid(forge, checkout, write_config):
    cfg, repo = setup(write_config, checkout)
    sha = forge.pr(7, {"CLAUDE.md": "rules from 7\n"})
    acc = Accept({sha})
    res = run(cfg, repo, forge, acc)
    assert res["overlays"] == [{"pr": 7, "sha": sha, "files": ["CLAUDE.md"]}]
    assert (tree.current(repo) / "CLAUDE.md").read_text() == "rules from 7\n"
    assert acc.calls == [["accept", "--strict", str(repo.path), "7", sha]]     # an argv list, never a shell


def test_pr_outside_the_overlay_paths_is_not_asked(forge, checkout, write_config):
    cfg, repo = setup(write_config, checkout)
    forge.pr(8, {"src/x.py": "y\n"})
    acc = Accept()
    run(cfg, repo, forge, acc)
    assert acc.calls == []


def test_head_moved_keeps_accepted_sha(forge, checkout, write_config):
    cfg, repo = setup(write_config, checkout)
    first = forge.pr(7, {"CLAUDE.md": "rules from 7\n"})
    acc = Accept({first})
    run(cfg, repo, forge, acc)
    forge.pr(7, {"CLAUDE.md": "rules from 7, pushed again\n"})
    res = run(cfg, repo, forge, acc, now=T0 + timedelta(minutes=20))
    assert res["overlays"][0]["sha"] == first
    assert (tree.current(repo) / "CLAUDE.md").read_text() == "rules from 7\n"
    (row,) = refresh.status(cfg)
    assert f"#7 accepted at {first[:7]}, head moved" in row["notes"]


def test_remembered_acceptance_rechecked(forge, checkout, write_config):
    cfg, repo = setup(write_config, checkout)
    sha = forge.pr(7, {"CLAUDE.md": "rules from 7\n"})
    run(cfg, repo, forge, Accept({sha}))
    res = run(cfg, repo, forge, Accept(), now=T0 + timedelta(minutes=20))   # a veto came: the command now fails
    assert res["overlays"] == [] and res["changed"]
    assert (tree.current(repo) / "CLAUDE.md").read_text() == "rules v1\n"


def test_closed_pr_drops_out(forge, checkout, write_config):
    cfg, repo = setup(write_config, checkout)
    sha = forge.pr(7, {"CLAUDE.md": "rules from 7\n"})
    acc = Accept({sha})
    run(cfg, repo, forge, acc)
    forge.open.clear()
    res = run(cfg, repo, forge, acc, now=T0 + timedelta(minutes=20))
    assert res["overlays"] == []


def test_unchanged_no_new_gen(forge, checkout, write_config):
    cfg, repo = setup(write_config, checkout)
    run(cfg, repo, forge, Accept())
    gen = tree.current(repo)
    res = run(cfg, repo, forge, Accept(), now=T0 + timedelta(minutes=20))
    assert not res["changed"] and tree.current(repo) == gen


def test_new_base_is_built(forge, checkout, write_config):
    cfg, repo = setup(write_config, checkout)
    run(cfg, repo, forge, Accept())
    base = forge.push_main({"CLAUDE.md": "rules v2\n"})
    res = run(cfg, repo, forge, Accept(), now=T0 + timedelta(minutes=20))
    assert res["changed"] and res["base"] == base
    assert (tree.current(repo) / "CLAUDE.md").read_text() == "rules v2\n"
    assert git(checkout, "rev-parse", "HEAD") != base          # the checkout itself is never moved


def test_refresh_offline_keeps_current(forge, checkout, write_config):
    cfg, repo = setup(write_config, checkout)
    run(cfg, repo, forge, Accept())
    gen = tree.current(repo)
    os.rename(forge.origin, forge.origin.with_name("gone.git"))
    res = run(cfg, repo, forge, Accept(), now=T0 + timedelta(minutes=20))
    assert res["error"] and "fetch" in res["error"] and tree.current(repo) == gen
    log = (tree.rules_root(repo) / "refresh.log").read_text()
    assert "fetch" in log
    (row,) = refresh.status(cfg)
    assert row["error"] == res["error"]


def test_every_overlay_reported_before_flip(forge, checkout, write_config):
    cfg, repo = setup(write_config, checkout)
    run(cfg, repo, forge, Accept())
    old = tree.current(repo)
    sha = forge.pr(7, {"CLAUDE.md": "rules from 7\n"})
    seen = []
    refresh.refresh(cfg, repo, gh=forge.gh, run_accept=Accept({sha}),
                    notify=lambda text: seen.append((text, tree.current(repo))), now=T0 + timedelta(minutes=20),
                    name="own/app")
    (text, current_then), = seen
    assert current_then == old
    assert f"own/app #7 at {sha[:7]}" in text and "CLAUDE.md" in text


def test_the_same_overlay_is_reported_once(forge, checkout, write_config):
    cfg, repo = setup(write_config, checkout)
    sha = forge.pr(7, {"CLAUDE.md": "rules from 7\n"})
    notes = []
    run(cfg, repo, forge, Accept({sha}), notes)
    forge.push_main({"src/x.py": "z\n"})                     # a new base rebuilds with the same overlay
    run(cfg, repo, forge, Accept({sha}), notes, now=T0 + timedelta(minutes=20))
    assert len(notes) == 1


def test_tampered_tree_rebuilt_and_reported(forge, checkout, write_config):
    cfg, repo = setup(write_config, checkout)
    run(cfg, repo, forge, Accept())
    gen = tree.current(repo)
    os.chmod(gen / "CLAUDE.md", 0o644)
    (gen / "CLAUDE.md").write_text("forged\n")
    notes = []
    res = run(cfg, repo, forge, Accept(), notes, now=T0 + timedelta(minutes=20))
    assert res["changed"] and tree.current(repo) != gen
    assert (tree.current(repo) / "CLAUDE.md").read_text() == "rules v1\n"
    assert any("changed outside herdr-kit" in n and "CLAUDE.md" in n for n in notes)


def test_status_json_shape(forge, checkout, write_config):
    cfg, repo = setup(write_config, checkout)
    sha = forge.pr(7, {"CLAUDE.md": "rules from 7\n"})
    run(cfg, repo, forge, Accept({sha}))
    (row,) = refresh.status(cfg)
    assert set(row) == {"repo", "path", "current", "base", "built_at", "overlays", "skipped", "notes", "error",
                        "text_from", "guards_from", "sessions_on_old"}
    assert row["repo"] == "app" and row["overlays"] == [{"pr": 7, "sha": sha, "files": ["CLAUDE.md"]}]
    json.dumps(row)


def test_status_without_a_tree(checkout, write_config):
    cfg, _repo = setup(write_config, checkout)
    (row,) = refresh.status(cfg)
    assert row["current"] is None and row["base"] is None


def test_old_generation_archived_then_removed(forge, checkout, write_config):
    cfg, repo = setup(write_config, checkout)
    run(cfg, repo, forge, Accept())
    g1 = tree.current(repo)
    forge.push_main({"CLAUDE.md": "rules v2\n"})
    run(cfg, repo, forge, Accept(), now=T0 + timedelta(minutes=20))
    g2 = tree.current(repo)
    forge.push_main({"CLAUDE.md": "rules v3\n"})
    run(cfg, repo, forge, Accept(), now=T0 + timedelta(minutes=40))
    g3 = tree.current(repo)
    loaded = config.state_dir() / "rules" / "loaded"
    loaded.mkdir(parents=True)
    (loaded / "s1.jsonl").write_text(json.dumps({"t": (T0 + timedelta(hours=25)).timestamp(),
                                                 "path": str(g2 / "CLAUDE.md")}) + "\n")
    run(cfg, repo, forge, Accept(), now=T0 + timedelta(hours=26))
    archive = config.state_dir() / "archive" / "rules"
    assert (archive / f"app-{g1.name}.tgz").is_file() and not g1.exists()
    assert g2.is_dir() and g3.is_dir()                       # g2 is in use, g3 is current
    assert not (tree.rules_root(repo) / "manifests" / f"{g1.name}.json").exists()


def test_refresh_all_due_only(forge, checkout, write_config):
    cfg, repo = setup(write_config, checkout)
    calls = []
    real = refresh.refresh
    try:
        refresh.refresh = lambda cfg, repo, **kw: calls.append(repo.name) or {"repo": repo.name}
        refresh.refresh_all(cfg, due_only=True, now=T0)
        assert calls == ["app"]                               # no tree yet: due
    finally:
        refresh.refresh = real
    run(cfg, repo, forge, Accept())
    calls.clear()
    refresh.refresh = lambda cfg, repo, **kw: calls.append(repo.name) or {"repo": repo.name}
    try:
        refresh.refresh_all(cfg, due_only=True, now=T0 + timedelta(minutes=5))
        assert calls == []
        refresh.refresh_all(cfg, due_only=True, now=T0 + timedelta(minutes=16))
        assert calls == ["app"]
    finally:
        refresh.refresh = real


def test_default_notify_goes_to_hq_and_the_desktop(monkeypatch, home, write_config):
    write_config('[features]\nhq = true\n[[session]]\nname = "one"\nprojects = []\n')
    cfg = config.load(check_paths=False)
    sent, alarms = [], []
    from herdr_kit import compact, inbox
    monkeypatch.setattr(inbox, "send", lambda to, body, **kw: sent.append((to, body, kw)) or ({}, None))
    monkeypatch.setattr(compact, "alarm", lambda sname, text: alarms.append(text))
    refresh.default_notify(cfg)("rules: own/app #7 overlaid")
    assert sent == [("one/HQ", "rules: own/app #7 overlaid",
                     {"sender": "herdr-kit rules", "wake": True, "system": True})]
    assert alarms == ["rules: own/app #7 overlaid"]


def test_cli_status_json(forge, checkout, write_config, capsys):
    from herdr_kit import cli
    cfg, repo = setup(write_config, checkout)
    run(cfg, repo, forge, Accept())
    cli.main(["rules", "status", "--json"])
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["repo"] == "app"
    cli.main(["rules", "status"])
    assert "app" in capsys.readouterr().out



def test_merge_without_rules_change_keeps_the_generation(forge, checkout, write_config):
    cfg, repo = setup(write_config, checkout)
    run(cfg, repo, forge, Accept())
    g1 = tree.current(repo)
    new_base = forge.push_main({"src/x.py": "y\n"})
    res = run(cfg, repo, forge, Accept(), now=T0 + timedelta(minutes=20))
    assert not res["changed"] and tree.current(repo) == g1
    assert tree.manifest(g1)["base"] == new_base and res["base"] == new_base
    assert [p.name for p in tree.rules_root(repo).iterdir() if p.name.startswith("2026")] == [g1.name]


def test_generation_a_live_session_runs_is_kept(forge, checkout, write_config, monkeypatch):
    from herdr_kit.rules import launch
    cfg, repo = setup(write_config, checkout)
    run(cfg, repo, forge, Accept())
    g1 = tree.current(repo)
    launch.prepare(repo, g1)
    variant = tree.rules_root(repo) / "launch" / f"{g1.name}+0123abcd"          # of a profile that has a marketplace
    variant.mkdir()
    (variant / "settings.json").write_text("{}\n")
    forge.push_main({"CLAUDE.md": "rules v2\n"})
    run(cfg, repo, forge, Accept(), now=T0 + timedelta(minutes=20))
    monkeypatch.setattr(launch, "live_generations", lambda: {("app", g1.name)})
    run(cfg, repo, forge, Accept(), now=T0 + timedelta(hours=26))
    assert g1.is_dir() and variant.is_dir()
    monkeypatch.setattr(launch, "live_generations", lambda: set())
    run(cfg, repo, forge, Accept(), now=T0 + timedelta(hours=27))
    assert not g1.exists() and not (tree.rules_root(repo) / "launch" / g1.name).exists() and not variant.exists()
    archive = config.state_dir() / "archive" / "rules" / f"app-{g1.name}.tgz"
    import tarfile
    with tarfile.open(archive) as t:
        assert {f"launch/{g1.name}/settings.json", f"launch/{variant.name}/settings.json"} <= set(t.getnames())


def test_refresh_holds_the_repo_lock(forge, checkout, write_config, monkeypatch):
    import fcntl
    cfg, repo = setup(write_config, checkout)
    real, seen = tree.build, []

    def build(*a, **k):
        with open(tree.rules_root(repo) / ".lock", "a") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                seen.append("free")
            except BlockingIOError:
                seen.append("held")
        return real(*a, **k)
    monkeypatch.setattr(tree, "build", build)
    run(cfg, repo, forge, Accept())
    assert seen == ["held"]


def test_half_built_generation_is_swept(forge, checkout, write_config):
    cfg, repo = setup(write_config, checkout)
    run(cfg, repo, forge, Accept())
    orphan = tree.rules_root(repo) / "20261027T210000-abcdef0-x1y2"
    (orphan / "sub").mkdir(parents=True)
    os.chmod(orphan / "sub", 0o555)
    run(cfg, repo, forge, Accept(), now=T0 + timedelta(minutes=20))
    assert not orphan.exists() and tree.current(repo).is_dir()
