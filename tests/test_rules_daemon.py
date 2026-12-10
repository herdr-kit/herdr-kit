# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The daemon, `hk start` and `hk doctor` keep the rules trees current and say when one is not."""
import json
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from herdr_kit import config
from herdr_kit.rules import daemon, refresh, tree

T0 = datetime(2026, 10, 27, 22, 0, tzinfo=timezone.utc)


@pytest.fixture
def cfg(tmp_path, home, write_config):
    repos = []
    for name in ("app", "lib"):
        r = tmp_path / name
        subprocess.run(["git", "init", "-q", str(r)], check=True)
        repos.append(r)
    write_config('[[session]]\nname = "one"\nprojects = []\n'
                 + "".join(f'[[rules.repo]]\npath = "{r}"\n' for r in repos))
    return config.load(check_paths=False)


@pytest.fixture
def calls(monkeypatch):
    seen = []

    def fake(cfg, repo, now=None, **kw):
        seen.append(repo.name)
        return {"repo": repo.name, "changed": True, "error": None}
    monkeypatch.setattr(refresh, "refresh", fake)
    return seen


def built(cfg, name, at, skipped=()):
    """A current generation of `name` built at `at` (a manifest, as tree.build writes it)."""
    repo = next(r for r in cfg.rules if r.name == name)
    root = tree.rules_root(repo)
    gen = root / f"gen-{at:%H%M%S}"
    gen.mkdir(parents=True)
    (root / "manifests").mkdir(exist_ok=True)
    (root / "manifests" / f"{gen.name}.json").write_text(json.dumps(
        {"base": "b" * 40, "overlays": [], "skipped": list(skipped), "digests": {}, "built_at": at.isoformat()}))
    tree.flip(repo, gen)


def test_tick_refreshes_one_repo_the_oldest_first(cfg, calls):
    built(cfg, "app", T0 - timedelta(minutes=40))
    built(cfg, "lib", T0 - timedelta(minutes=60))
    daemon.tick(cfg, now=T0)
    assert calls == ["lib"]


def test_tick_refreshes_a_repo_without_tree_first(cfg, calls):
    built(cfg, "app", T0 - timedelta(minutes=60))
    daemon.tick(cfg, now=T0)
    assert calls == ["lib"]


def test_tick_skips_what_is_not_due(cfg, calls):
    built(cfg, "app", T0 - timedelta(minutes=5))
    built(cfg, "lib", T0 - timedelta(minutes=10))
    daemon.tick(cfg, now=T0)
    assert calls == []


def test_before_reload_refreshes_the_agents_repo(cfg, calls, tmp_path):
    (tmp_path / "app" / "sub").mkdir()
    daemon.before_reload(cfg, str(tmp_path / "app" / "sub"))
    daemon.before_reload(cfg, str(tmp_path))                     # not a managed repository
    assert calls == ["app"]


def test_compact_refreshes_before_sending(cfg, monkeypatch, tmp_path):
    from herdr_kit import compact, herdr
    order = []
    monkeypatch.setattr(daemon, "before_reload", lambda cfg, path, now=None: order.append(("refresh", path)))
    monkeypatch.setattr(herdr, "result", lambda *a, **k: {"agent": {"agent_status": "idle", "state_change_seq": 1}})
    monkeypatch.setattr(herdr, "call", lambda *a, **k: "ansi" in a or order.append(("prompt", a[-1])))
    monkeypatch.setattr(compact, "log", lambda e: None)
    s = cfg.sessions[0]
    ag = {"pane_id": "w1:p1", "name": "dev", "agent_status": "idle", "state_change_seq": 1,
          "cwd": str(tmp_path / "app")}
    base = {"claude_session": "s", "pane": "w1:p1", "agent": "dev", "ctx_before": 1, "phase": "soft"}
    compact.act(s, ag, {}, {}, base, 0, {"dry_run": False}, "compact", "/compact", "r", {}, True, "/x",
                cfg=cfg)
    assert order == [("refresh", str(tmp_path / "app")), ("prompt", "/compact")]


def test_refresh_error_does_not_block_compact(cfg, monkeypatch, tmp_path):
    from herdr_kit import compact, herdr
    order, logged = [], []

    def boom(cfg, repo, **kw):
        raise OSError("disk full")
    monkeypatch.setattr(refresh, "refresh", boom)
    monkeypatch.setattr(herdr, "result", lambda *a, **k: {"agent": {"agent_status": "idle", "state_change_seq": 1}})
    monkeypatch.setattr(herdr, "call", lambda *a, **k: "ansi" in a or order.append(a[-1]))
    monkeypatch.setattr(compact, "log", logged.append)
    s = cfg.sessions[0]
    ag = {"pane_id": "w1:p1", "name": "dev", "agent_status": "idle", "state_change_seq": 1,
          "cwd": str(tmp_path / "app")}
    base = {"claude_session": "s", "pane": "w1:p1", "agent": "dev", "ctx_before": 1, "phase": "soft"}
    compact.act(s, ag, {}, {}, base, 0, {"dry_run": False}, "clear", "/clear", "r", {}, True, "/x", cfg=cfg)
    assert order == ["/clear"]
    assert any(e.get("action") == "rules_error" and "disk full" in e.get("error", "") for e in logged)


def test_dry_run_does_not_refresh(cfg, monkeypatch, calls, tmp_path):
    from herdr_kit import compact
    monkeypatch.setattr(compact, "log", lambda e: None)
    ag = {"pane_id": "w1:p1", "name": "dev", "agent_status": "idle", "cwd": str(tmp_path / "app")}
    base = {"claude_session": "s", "pane": "w1:p1", "agent": "dev", "ctx_before": 1, "phase": "soft"}
    compact.act(cfg.sessions[0], ag, {}, {}, base, 0, {"dry_run": True}, "compact", "/compact", "r", {}, True, "/x",
                cfg=cfg)
    assert calls == []


def test_start_refreshes_once(cfg, calls, tmp_path):
    daemon.before_start(cfg, str(tmp_path / "app"))
    assert calls == ["app"]


def test_doctor_warns_old_tree(cfg, monkeypatch):
    built(cfg, "app", datetime.now(timezone.utc) - timedelta(minutes=31))
    built(cfg, "lib", datetime.now(timezone.utc) - timedelta(minutes=5))
    rows = []
    daemon.doctor_check(cfg, lambda state, what, hint="", id=None, **k: rows.append((state, what, id)))
    warns = [w for s, w, i in rows if s == "!" and i == "rules_tree"]
    assert len(warns) == 1 and "app" in warns[0] and "31 min" in warns[0]


def test_doctor_warns_missing_tree_and_last_error(cfg):
    built(cfg, "app", datetime.now(timezone.utc))
    (tree.rules_root(cfg.rules[0]) / "last.json").write_text(json.dumps({"error": "git fetch origin main failed"}))
    rows = []
    daemon.doctor_check(cfg, lambda state, what, hint="", id=None, **k: rows.append((state, what, id)))
    text = " | ".join(w for _s, w, _i in rows)
    assert "app: last refresh failed: git fetch origin main failed" in text
    assert "lib: no rules tree yet" in text


def test_doctor_warns_skipped_overlay(cfg):
    built(cfg, "app", datetime.now(timezone.utc), skipped=[{"pr": 7, "sha": "c" * 40, "reason": "conflicts with #5"}])
    built(cfg, "lib", datetime.now(timezone.utc))
    rows = []
    daemon.doctor_check(cfg, lambda state, what, hint="", id=None, **k: rows.append((state, what, id)))
    assert any("app: #7 at ccccccc skipped (conflicts with #5)" in w for _s, w, _i in rows)


def test_doctor_silent_without_rules(home, write_config):
    write_config('[[session]]\nname = "one"\nprojects = []\n')
    rows = []
    daemon.doctor_check(config.load(check_paths=False), lambda *a, **k: rows.append(a))
    assert rows == []


def test_quiet_repo_not_due_after_an_unchanged_refresh(cfg, calls):
    for name in ("app", "lib"):
        built(cfg, name, T0 - timedelta(minutes=60))
        repo = next(r for r in cfg.rules if r.name == name)
        (tree.rules_root(repo) / "last.json").write_text(json.dumps(
            {"at": (T0 - timedelta(minutes=5)).isoformat(), "ok_at": (T0 - timedelta(minutes=5)).isoformat(),
             "error": None}))
    daemon.tick(cfg, now=T0)
    assert calls == []


def test_doctor_age_from_the_last_good_refresh(cfg):
    for name in ("app", "lib"):
        built(cfg, name, datetime.now(timezone.utc) - timedelta(hours=3))
        repo = next(r for r in cfg.rules if r.name == name)
        (tree.rules_root(repo) / "last.json").write_text(json.dumps(
            {"at": datetime.now(timezone.utc).isoformat(), "ok_at": datetime.now(timezone.utc).isoformat(),
             "error": None}))
    rows = []
    daemon.doctor_check(cfg, lambda state, what, hint="", id=None, **k: rows.append((state, what, id)))
    assert not [w for s, w, i in rows if s == "!" and i == "rules_tree"]


def test_compact_refreshes_before_the_idle_check(cfg, monkeypatch, tmp_path):
    from herdr_kit import compact, herdr
    order = []
    monkeypatch.setattr(daemon, "before_reload", lambda cfg, path, now=None: order.append("refresh"))

    def result(*a, **k):
        order.append("idle check")
        return {"agent": {"agent_status": "idle", "state_change_seq": 1}}
    monkeypatch.setattr(herdr, "result", result)
    monkeypatch.setattr(herdr, "call", lambda *a, **k: "ansi" in a or order.append("prompt"))
    monkeypatch.setattr(compact, "log", lambda e: None)
    ag = {"pane_id": "w1:p1", "name": "dev", "agent_status": "idle", "state_change_seq": 1,
          "cwd": str(tmp_path / "app")}
    base = {"claude_session": "s", "pane": "w1:p1", "agent": "dev", "ctx_before": 1, "phase": "soft"}
    compact.act(cfg.sessions[0], ag, {}, {}, base, 0, {"dry_run": False}, "compact", "/compact", "r", {}, True,
                "/x", cfg=cfg)
    assert order == ["refresh", "idle check", "prompt"]


@pytest.mark.parametrize("halt,send,watches", [(True, True, True), (False, True, False), (False, False, True)])
def test_no_rules_action_when_halted_or_dry(cfg, monkeypatch, calls, tmp_path, halt, send, watches):
    from herdr_kit import compact, herdr
    from herdr_kit.rules import launch
    halt_file = tmp_path / "halt"
    if halt:
        halt_file.write_text("x")
    cfg.compact["halt_file"] = str(halt_file)
    monkeypatch.setattr(herdr, "sessions", lambda: {})
    monkeypatch.setattr(compact, "log", lambda e: None)
    restarts = []
    monkeypatch.setattr(launch, "guard_tick", lambda *a, **k: restarts.append(a))
    compact._rules_guards_at[0] = 0.0
    compact.tick(cfg, now=10_000.0, send=send, watches=watches)
    assert calls == [] and restarts == []
