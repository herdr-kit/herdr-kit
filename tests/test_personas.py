# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Persona matrix: what works, degrades or fails for a user whose machine is not the maintainer's.

Personas (each one differs from a full install in one way, everything else hermetic: temporary HOME,
fake `herdr`, no launchd/systemd, no network, no real ~/.claude*):

- minimal: herdr only; no config file, no context records, no [hq], no plugin config dir.
- no-records: a config with a project and [compact] on, but no context-steward records (transcripts exist).
- no-git-checkout: herdr-kit installed as a plain folder (a tarball), no .git.
- no-git-binary: git missing from PATH.
- other-marketplace: Claude Code plugins from a marketplace other than the default one.
- no-hq: a config without [hq] (features.hq off), context-steward records present.
- single-claude-profile: one Claude account in the default folder; no [[profile]], no [[pool]], no session.

Each test asserts today's behaviour. A known gap is written as the behaviour we want and marked
`xfail(strict=True)`: the PR that closes the gap turns the test green, strict mode then fails the run
until that PR removes the marker. `raises=` pins the failure we expect today, so a test that breaks for
another reason is not silently counted as the known gap.
"""
import itertools
import json
import os
import shutil
import subprocess
import sys
import time
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

import public_tokens
from herdr_kit import activate, cli, compact, config, context, doctor, herdr, keybindings, restart, rollout, setup, update

ROOT = Path(__file__).resolve().parents[1]
T0 = 1_800_000_000.0
PERSONAS = ("minimal", "no-records", "no-git-checkout", "no-git-binary", "other-marketplace", "no-hq",
            "single-claude-profile")

PROJECT = '[[project]]\nname = "rk"\npath = "~/rk"\nagents = ["reviewer"]\n'
COMPACT = ('[compact]\nenabled = true\ndry_run = false\nsoft_threshold = 300000\nhard_threshold = 500000\n'
           'min_idle_seconds = 60\ncooldown_minutes = 30\n')


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def bin_dir(path, *tools):
    """A PATH folder holding only the given tools (symlinks to the real ones; python3 = this interpreter)."""
    path.mkdir(parents=True, exist_ok=True)
    for tool in tools:
        real = sys.executable if tool == "python3" else shutil.which(tool)
        if real:
            (path / tool).symlink_to(real)
    return path


def copy_tree(dest):
    """herdr-kit as a plain folder, the way a tarball would unpack it."""
    shutil.copytree(ROOT, dest, ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache", ".ruff_cache",
                                                              ".managed", ".venv", "node_modules"))
    return dest


class Persona:
    def __init__(self, name, home, fake, monkeypatch):
        self.name, self.home, self.fake, self.mp = name, home, fake, monkeypatch
        self.cdir = home / ".claude"                    # one Claude profile, the default folder
        self.records = home / "records"
        self.install = None
        self.cfg = None

    def load(self):
        self.cfg = config.load()
        return self.cfg

    def herdr_state(self, agents=(), workspaces=()):
        self.fake.set({"sessions": {"default": {"running": True, "workspaces": list(workspaces),
                                                "agents": list(agents)}}})

    def agent(self, status="idle", sid="sid-1"):
        self.herdr_state(agents=[{"name": "reviewer", "agent": "claude", "pane_id": "w1:p1", "workspace_id": "w1",
                                  "agent_status": status, "agent_session": {"value": sid}}],
                         workspaces=[{"id": "w1", "label": "rk", "tabs": [], "panes": []}])

    def record(self, ctx, sid="sid-1", updated=T0 - 600, left=3000):
        self.records.mkdir(exist_ok=True)
        (self.records / f"{sid}.json").write_text(json.dumps({
            "schema": 1, "context_tokens": ctx, "updated_at": iso(updated), "cache": {"expires_at": iso(T0 + left)}}))

    def transcript(self, ctx, sid="sid-1", at=T0 - 600):
        d = self.cdir / "projects" / "-rk"
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{sid}.jsonl"
        path.write_text(json.dumps({"type": "assistant", "timestamp": iso(at), "message": {
            "usage": {"input_tokens": 10, "cache_read_input_tokens": ctx - 10, "cache_creation_input_tokens": 0}}}) + "\n")
        os.utime(path, (at, at))

    def plugins(self, entries):
        """installed_plugins.json with user-scope plugins {id: (version, updated epoch)}."""
        (self.cdir / "plugins").mkdir(parents=True, exist_ok=True)
        (self.cdir / "plugins" / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": {
            pid: [{"scope": "user", "version": v, "lastUpdated": iso(at)}] for pid, (v, at) in entries.items()}}))

    def plugin_version(self, pid, version, files):
        name, _, market = pid.partition("@")
        root = self.cdir / "plugins" / "cache" / market / name / version
        for rel, text in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text)
        (root / ".claude-plugin").mkdir(parents=True, exist_ok=True)
        (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"version": version}))
        return root

    def prompts(self):
        return [c["args"][2:4] for c in self.fake.calls() if c["args"][:2] == ["agent", "prompt"]]

    def quiet_doctor(self):
        """Herdr 0.9.3 with the plugin linked, shell hook and shortcuts in place: doctor then shows what the
        persona itself lacks, not what this test machine lacks."""
        self.mp.setattr(herdr, "version", lambda: (0, 9, 3))
        self.mp.setattr(setup, "plugin_status", lambda: "linked")
        self.mp.setattr(setup, "rc_installed", lambda shell=None: True)
        self.mp.setattr(setup, "integration_state", lambda kind, env=None: "current")
        self.mp.setattr(keybindings, "present", lambda: True)
        self.mp.setattr(compact, "service_state", lambda: "running")


@pytest.fixture
def make(home, write_config, fake_herdr, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(home / ".local" / "state"))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / ".local" / "share"))
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(home))    # git never finds a repository above HOME
    monkeypatch.setattr(compact, "alarm", lambda session, text: None)
    import herdr_kit.hooks
    monkeypatch.setattr(herdr_kit.hooks, "attached", lambda session: False)
    (home / "rk").mkdir()

    def build(name):
        p = Persona(name, home, fake_herdr, monkeypatch)
        p.herdr_state()
        if name == "minimal":
            pass                                            # no config file at all
        elif name == "no-records":
            write_config(COMPACT + PROJECT)                 # default [context] state_dir: absent without the plugin
        elif name == "no-git-checkout":
            write_config(PROJECT)
            p.install = copy_tree(home / "install")
            monkeypatch.setattr(update, "ROOT", p.install)
            monkeypatch.setattr(doctor, "ROOT", p.install)
        elif name == "no-git-binary":
            write_config(PROJECT)
            p.install = home / "install"                    # update.git must never reach the real checkout
            (p.install / ".git").mkdir(parents=True)
            (p.install / "VERSION").write_text("0.0.0\n")
            monkeypatch.setattr(update, "ROOT", p.install)
            monkeypatch.setenv("PATH", str(bin_dir(home / "bin", "python3")))   # python3 for the fake herdr
            assert shutil.which("git") is None
        elif name == "other-marketplace":
            write_config(PROJECT)
            p.plugins({"tool@acme": ("1.0.1", T0 - 600)})
        elif name == "no-hq":
            write_config(f'[context]\nstate_dir = "{p.records}"\n' + COMPACT + PROJECT)
            p.record(350_000)
        elif name == "single-claude-profile":
            write_config(PROJECT)                           # nothing about profiles or pools
        else:
            raise AssertionError(name)
        p.load()
        return p
    return build


# --- every persona ------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", PERSONAS)
def test_core_up_and_status_work_for_every_persona(make, name, capsys):
    p = make(name)
    cli.main(["up"])
    cli.main(["status"])
    out = capsys.readouterr().out
    assert "\ndefault       0 agent(s)" in out and "ok: " in out, out
    creates = [c["args"] for c in p.fake.calls() if c["args"][:2] == ["workspace", "create"]]
    assert [c[c.index("--label") + 1] for c in creates] == ([] if name == "minimal" else ["rk"])
    made = [d for base in (p.home / ".config", p.home / ".local" / "state") if base.is_dir() for d in base.iterdir()]
    org_name = public_tokens.pattern("org-name")     # the guard's organisation-name pattern: nothing herdr-kit creates may match it
    assert made and not [d for d in made if org_name.search(d.name)]


@pytest.mark.parametrize("name", PERSONAS)
def test_doctor_reports_no_failure_for_every_persona(make, name, capsys):
    """Warnings are fine (a missing optional part); a failure (✗) means the persona cannot use herdr-kit."""
    p = make(name)
    p.quiet_doctor()
    rc = doctor.run()
    out = capsys.readouterr().out
    assert rc == 0 and "✗" not in out, out


# --- minimal ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text", [None, ""])
def test_minimal_absent_or_empty_config_is_one_default_session(home, text, write_config):
    if text is not None:
        write_config(text)
    cfg = config.load()
    assert [s.name for s in cfg.sessions] == ["default"] and cfg.projects == []
    assert cfg.feature("hq") is False and cfg.compact["enabled"] is False and cfg.compact["dry_run"] is True


def test_minimal_context_degrades_to_no_record_and_names_context_steward(make, capsys):
    p = make("minimal")
    p.agent()
    context.run(p.cfg, p.cfg.sessions)
    out = capsys.readouterr().out
    assert "no record" in out and context.DOC in out and context.PLUGIN in out


def test_minimal_compact_is_off_by_default_and_sends_nothing(make):
    p = make("minimal")
    p.agent()
    p.transcript(900_000)
    rows = compact.tick(p.cfg, now=T0)
    assert [r["ctx_source"] for r in rows] == ["transcript-only"] and p.prompts() == []
    assert compact.tick(p.cfg, now=T0 + 600)[0]["action"] == "none" and p.prompts() == []
    log = [json.loads(x) for x in compact.log_path().read_text().splitlines()]
    assert [(e["action"], e["reason"]) for e in log] == [("halted", "enabled = false")]


def test_minimal_activate_reports_nothing_without_a_claude_folder(make, capsys):
    p = make("minimal")
    p.agent()
    activate.drift(p.cfg)
    assert [r["stale"] for r in activate.rows(p.cfg)] == [[]]
    assert rollout.classify_cmd(p.cfg) == []
    assert "no plugin updated in the last 2 day(s)" in capsys.readouterr().out


# --- no-records ------------------------------------------------------------------------------------------

def test_no_records_compact_with_size_source_record_says_no_record(make, write_config):
    p = make("no-records")
    write_config(COMPACT + 'size_source = "record"\n' + PROJECT)
    p.load()
    p.agent()
    p.transcript(900_000)
    compact.tick(p.cfg, now=T0)
    row = compact.tick(p.cfg, now=T0 + 61)[0]
    assert (row["action"], row["reason"]) == ("none", "no record")
    assert p.prompts() == []


@pytest.mark.parametrize("ctx, phase", [(350_000, "soft"), (900_000, "hard")])
def test_no_records_compact_sizes_the_context_from_the_transcript(make, ctx, phase):
    p = make("no-records")                                # no size_source key: the default sizes from the transcript
    p.agent()
    p.transcript(ctx)                                  # no cache_creation split: the cache state is unknown
    compact.tick(p.cfg, now=T0)
    row = compact.tick(p.cfg, now=T0 + 61)[0]
    assert (row["ctx"], row.get("ctx_source"), row["phase"]) == (ctx, "transcript-only", phase)
    if phase == "hard":                                # unknown cache: hard asks to prepare first, never /compact
        assert row["action"] == "prepare"
        assert len(p.prompts()) == 1 and "READY-FOR-COMPACT id=" in p.prompts()[0][1]
    else:                                              # unknown cache: soft waits
        assert row["action"] == "none" and "cache state unknown" in row["reason"]
        assert p.prompts() == []


def test_no_records_context_says_no_record_even_with_a_transcript(make, capsys):
    p = make("no-records")
    p.agent()
    p.transcript(350_000)
    context.run(p.cfg, p.cfg.sessions)
    out = capsys.readouterr().out
    assert "no record" in out and "350k" not in out


def test_no_records_doctor_warns_and_names_the_plugin_install(make, capsys):
    p = make("no-records")
    p.quiet_doctor()
    assert doctor.run() == 0
    out = capsys.readouterr().out
    assert "! context records:" in out and f"/plugin install {context.PLUGIN}@<marketplace>" in out


def test_no_records_hold_and_release_work_without_records(make, monkeypatch):
    p = make("no-records")
    p.agent()
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", "default")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")
    compact.hold("30m", "deploy")
    assert compact.hold_for("default/w1:p1", compact.time.time())["reason"] == "deploy"
    compact.hold(None, None, release=True)
    assert compact.holds() == {}


# --- no-git-checkout ----------------------------------------------------------------------------------

def hk(persona, *args):
    stubs = bin_dir(persona.home / "stubs")
    for tool in ("launchctl", "systemctl"):           # a service must never be installed for real
        (stubs / tool).write_text(f'#!/bin/sh\necho "$0 $*" >> {persona.home / "service-calls"}\nexit 1\n')
        (stubs / tool).chmod(0o755)
    env = {**os.environ, "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}", "HERDR_KIT_PYTHON": sys.executable,
           "HERDR_KIT_NO_AUTO_UPDATE": "1"}
    return subprocess.run([str(persona.install / "bin" / "herdr-kit"), *args], env=env, capture_output=True,
                          text=True, timeout=60)


def test_no_git_checkout_version_falls_back_to_the_version_file(make):
    p = make("no-git-checkout")
    v = (p.install / "VERSION").read_text().strip()
    r = hk(p, "version")
    assert r.returncode == 0 and r.stdout.strip() == f"herdr-kit {v} ({v})", r.stdout + r.stderr


def test_no_git_checkout_update_refuses(make):
    p = make("no-git-checkout")
    r = hk(p, "update")
    assert f"{p.install} is not a git checkout; reinstall with install.sh, or install a release archive" in r.stdout, \
        r.stdout + r.stderr


def test_no_git_checkout_unpacked_release_update_says_what_to_do(make):
    p = make("no-git-checkout")
    (p.install / "RELEASE").write_text('tag = "v0.0.1"\ncommit = "0"\n')
    r = hk(p, "update")
    assert "was installed from a release archive and does not update itself" in r.stdout, r.stdout + r.stderr
    assert "hk compact install --release-file" in r.stdout
    assert hk(p, "update", "--auto").returncode == 0 and not (p.home / ".cache" / "herdr-kit" / "update.log").exists()


def test_no_git_checkout_compact_install_release_fails_before_installing(make):
    p = make("no-git-checkout")
    r = hk(p, "compact", "install", "--release", "v0.0.1")
    assert r.returncode != 0 and f"{p.install} is not a git checkout; use --release-file" in r.stderr, \
        r.stdout + r.stderr
    assert not (p.home / ".local" / "share" / "herdr-kit" / "releases").exists()
    assert not (p.home / "service-calls").exists()


def test_no_git_checkout_release_file_with_a_wrong_checksum_installs_nothing(make):
    p = make("no-git-checkout")
    archive = p.home / "herdr-kit-0.0.1.tar.gz"
    archive.write_bytes(b"not checked yet")
    r = hk(p, "compact", "install", "--release-file", str(archive), "--sha256", "0" * 64)
    assert r.returncode != 0 and "does not match" in r.stderr and "not installing" in r.stderr, r.stdout + r.stderr
    assert not (p.home / ".local" / "share" / "herdr-kit" / "releases").exists()
    assert not (p.home / "service-calls").exists()


def test_no_git_checkout_restart_log_names_the_build_without_a_sha(make):
    p = make("no-git-checkout")
    r = subprocess.run([sys.executable, "-c", "from herdr_kit import restart; print(restart.build())"],
                       env={**os.environ, "PYTHONPATH": str(p.install / "lib")}, capture_output=True, text=True,
                       timeout=30)
    v = (p.install / "VERSION").read_text().strip()
    assert r.stdout.strip() == f"herdr-kit {v} ?", r.stdout + r.stderr


def test_no_git_checkout_doctor_says_development_checkout(make, capsys):
    p = make("no-git-checkout")
    p.quiet_doctor()
    assert doctor.run() == 0
    out = capsys.readouterr().out
    assert f"at {p.install} — development checkout" in out and "✓ git" in out


# --- no-git-binary ------------------------------------------------------------------------------------

def test_no_git_binary_doctor_marks_git_optional(make, capsys):
    p = make("no-git-binary")
    p.quiet_doctor()
    rc = doctor.run()
    out = capsys.readouterr().out
    assert "✗ git" not in out, "missing git is a warning: only update and --release need it"
    assert rc == 0 and "! git" in out


def test_no_git_binary_version_prints_the_version(make, capsys):
    make("no-git-binary")
    cli.main(["version"])
    assert capsys.readouterr().out.strip() == "herdr-kit 0.0.0 (0.0.0)"


def test_no_git_binary_update_fails_with_a_message(make):
    make("no-git-binary")
    msg = update.update()
    assert msg.startswith("update failed: git not found") and "release archive" in msg


def test_no_git_binary_compact_install_release_fails_before_installing(make):
    p = make("no-git-binary")
    with pytest.raises(SystemExit, match="git not found; use --release-file"):     # a message, not a traceback
        compact.install_release("v0.0.1")
    assert not (p.home / ".local" / "share" / "herdr-kit" / "releases").exists()


def test_no_git_binary_restart_log_names_the_build_without_a_sha(make):
    make("no-git-binary")
    assert restart.build().endswith(" ?")


def test_no_git_binary_context_and_compact_work(make, write_config):
    p = make("no-git-binary")
    write_config(f'[context]\nstate_dir = "{p.records}"\n' + COMPACT + PROJECT)
    p.load()
    p.agent()
    p.record(350_000)
    compact.tick(p.cfg, now=T0)
    row = compact.tick(p.cfg, now=T0 + 61)[0]
    assert (row["phase"], row["action"]) == ("soft", "prepare")


# --- other-marketplace --------------------------------------------------------------------------------

@pytest.fixture
def market(make, monkeypatch):
    p = make("other-marketplace")
    now = compact.time.time()
    p.plugins({"tool@acme": ("1.0.1", now - 600)})
    p.plugin_version("tool@acme", "1.0.0", {"skills/s/SKILL.md": "a"})
    p.plugin_version("tool@acme", "1.0.1", {"skills/s/SKILL.md": "b",
                                            "hooks/g.sh": "grep -q 'rm -rf' && exit 2; exit 0\n"})
    monkeypatch.setattr(activate, "process_start", lambda sname, pane: now - 7200)
    p.agent()
    ex = config.config_dir() / "exercises"
    ex.mkdir(parents=True)
    (ex / "tool.json").write_text(json.dumps([
        {"name": "blocks rm", "hook": "hooks/g.sh", "input": {"tool_input": {"command": "rm -rf /"}}, "expect": "deny"},
        {"name": "lets ls through", "hook": "hooks/g.sh", "input": {"tool_input": {"command": "ls"}}, "expect": "allow"}]))
    return p


def clock(**fns):
    """A stand-in for the `time` module that only activate sees. Patching time.sleep itself would also reach
    subprocess, whose wait with a timeout sleeps: under load a herdr call made before the reload then fired the
    fake sleep early."""
    return types.SimpleNamespace(**{"time": time.time, "monotonic": time.monotonic, "sleep": time.sleep, **fns})


def test_reload_reads_the_pane_at_least_once_whatever_the_clock_does(market, monkeypatch):
    """A clock step (a CI VM paused, NTP) between setting the deadline and the first check must not fail a reload
    whose line is already there: the wait uses a monotonic clock and always reads the pane once."""
    text = {"reviewer": ""}
    monkeypatch.setattr(activate, "pane_text", lambda sname, agent, lines=80: text[agent])
    # every reading of either clock is 1000 s after the one before
    monkeypatch.setattr(activate, "time", clock(sleep=lambda s: text.update(reviewer="Reloaded: 1 plugin"),
                                                monotonic=itertools.count(0.0, 1000.0).__next__,
                                                time=itertools.count(0.0, 1000.0).__next__))
    assert activate.reload_one("s", "reviewer") == (True, "Reloaded: 1 plugin")


def test_other_marketplace_drift_lists_its_plugins(market):
    assert [r["stale"] for r in activate.rows(market.cfg)] == [["tool@acme 1.0.1"]]


def test_other_marketplace_reload_types_reload_plugins(market, monkeypatch):
    text = {"reviewer": ""}
    monkeypatch.setattr(activate, "pane_text", lambda sname, agent, lines=80: text[agent])
    monkeypatch.setattr(activate, "time", clock(sleep=lambda s: text.update(reviewer="Reloaded: 1 plugin")))
    done = activate.reload(market.cfg)
    assert market.prompts() == [["reviewer", "/reload-plugins"]] and done[0]["action"] == "reloaded"


def test_other_marketplace_classify_works_when_the_marketplace_is_named(market, capsys):
    out = rollout.classify_cmd(market.cfg, market="acme", as_json=True)
    assert [(r["plugin"], r["old"], r["new"], r["class"]) for r in out] == [("tool@acme", "1.0.0", "1.0.1", "C")]   # a blocking hook appeared


def test_other_marketplace_classify_by_default(market, capsys):
    out = rollout.classify_cmd(market.cfg, as_json=True)
    assert [r["plugin"] for r in out] == ["tool@acme"]           # no marketplace set: every marketplace


def test_other_marketplace_exercise_works_with_the_full_id(market, capsys):
    assert rollout.exercise(market.cfg, "tool@acme") is True
    assert "tool@acme 1.0.1: passed (2/2)" in capsys.readouterr().out


def test_other_marketplace_exercise_by_plugin_name(market, capsys):
    ok = rollout.exercise(market.cfg, "tool")
    assert ok is True, "a bare name matches the one installed plugin of that name: " + capsys.readouterr().out


# --- no-hq --------------------------------------------------------------------------------------------

def test_no_hq_has_no_hq_workspace_and_no_context_tab(make, write_config):
    p = make("no-hq")
    tabs = [t.label for pr in p.cfg.projects for t in pr.tabs]
    assert p.cfg.project("hq") is None and config.CONTEXT_TAB not in tabs
    write_config(f'[features]\nhq = true\n[hq]\npath = "{p.home / "hq"}"\n' + PROJECT)   # positive control
    with_hq = config.load()
    assert with_hq.project("hq") and config.CONTEXT_TAB in [t.label for t in with_hq.project("hq").tabs]


def test_no_hq_up_creates_no_hq_folder(make):
    p = make("no-hq")
    cli.main(["up"])
    assert not p.cfg.hq_dir.exists()


def test_no_hq_context_command_works(make, capsys):
    p = make("no-hq")
    p.agent()
    cli.main(["context"])
    out = capsys.readouterr().out
    assert "350k" in out and "no record" not in out


def test_no_hq_compact_acts_without_an_hq_lease(make):
    p = make("no-hq")
    p.agent()
    compact.tick(p.cfg, now=T0)
    row = compact.tick(p.cfg, now=T0 + 61)[0]
    assert (row["phase"], row["action"]) == ("soft", "prepare")
    assert p.prompts()[0][0] == "reviewer" and "READY-FOR-COMPACT" in p.prompts()[0][1]


# --- single-claude-profile ----------------------------------------------------------------------------

def test_single_claude_profile_demands_nothing_new(make, capsys):
    """One account, no [[profile]] and no [[pool]]: one implicit profile in the default pool, and nothing new in
    hk profile, hk pool or hk doctor (no pool warning)."""
    p = make("single-claude-profile")
    assert "[[profile]]" not in p.home.joinpath(".config", "herdr-kit", "config.toml").read_text()
    assert [(x.name, x.pool, x.implicit) for x in p.cfg.profiles] == [("claude", "default", True)]
    assert [x.name for x in p.cfg.pools] == ["default"]
    cli.main(["profile", "list"])
    lines = capsys.readouterr().out.splitlines()
    assert [ln.split() for ln in lines[1:]] == [["claude", "default", str(p.cdir), "default", "(implicit)"]]
    cli.main(["pool", "list"])
    lines = capsys.readouterr().out.splitlines()
    assert [ln.split() for ln in lines[1:]] == [["default", "claude", "default", "yes", "-"]]
    p.quiet_doctor()
    report = doctor.collect(False, None)
    assert report["exit_code"] == 0
    assert not [r for r in report["checks"] if (r["id"] or "").startswith("pool_") or r["what"].startswith("pools:")]


# --- HQ without Herdr ---------------------------------------------------------------------------------

def test_hq_without_operator_reads_map_and_runs_platform_itself(make, write_config, capsys):
    p = make("no-hq")
    write_config(f'[features]\nhq = true\n[hq]\npath = "{p.home / "hq"}"\n' + PROJECT)   # no [hq] specialists
    cli.main(["map", "--section", "platform"])
    assert "operator: none — run platform actions yourself with hk" in capsys.readouterr().out
    cli.main(["up"])
    assert "hk map" in (p.home / "hq" / "AGENTS.md").read_text()


# --- CI view ------------------------------------------------------------------------------------------

def test_ci_view_absent_config_changes_nothing(make, write_config, capsys):
    """No [ci_view]: no CI tab, `hk ci view` says how to enable it, doctor stays clean."""
    p = make("no-hq")
    write_config(f'[features]\nhq = true\n[hq]\npath = "{p.home / "hq"}"\n' + PROJECT)
    cfg = config.load()
    assert cfg.ci_view["enabled"] is False
    assert config.CI_TAB not in [t.label for t in cfg.project("hq").tabs]
    p.quiet_doctor()
    assert doctor.run() == 0
    assert "✗" not in capsys.readouterr().out
    with pytest.raises(SystemExit) as e:
        cli.main(["ci", "view", "--once"])
    assert e.value.code == 0 and "[ci_view]\nenabled = true" in capsys.readouterr().out


def test_no_project_names_in_ciview():
    """The CI view is generic: no organisation or project name in its code, fixtures or examples."""
    names = [public_tokens.pattern(t) for t in ("org-name", "org-project", "agent-name")]
    files = [f for d in ("lib/herdr_kit/ciview", "tests/fixtures/ciview") for f in (ROOT / d).rglob("*") if f.is_file()]
    examples = [ROOT / "docs" / "examples" / n for n in ("ci-view.toml", "board-v1.json")]
    assert files and all(e.is_file() for e in examples)
    files += examples
    hits = [(str(f.relative_to(ROOT)), n.pattern) for f in files if f.suffix != ".pyc" for n in names if n.search(f.read_text())]
    assert not hits, hits
