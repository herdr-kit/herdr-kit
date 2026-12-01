# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""One target for the Herdr plugin link: the running code's plugin/, or the release the compact daemon runs."""
import json

import pytest

from herdr_kit import compact, doctor, herdr, setup, update
from herdr_kit.reconcile import ROOT

CHECKOUT_PLUGIN = (ROOT / "plugin").resolve()


@pytest.fixture
def plugins(home, write_config, fake_herdr, monkeypatch):
    """Herdr 0.9.3 whose plugin list shows herdr-kit linked where `state["linked"]` says; plugin calls recorded."""
    write_config('[defaults]\nagent = "none"\n')
    monkeypatch.setattr(herdr, "version", lambda: (0, 9, 3))
    monkeypatch.setattr(compact.platform, "system", lambda: "Darwin")      # the daemon from a launchd plist
    real = herdr.call

    class Plugins:
        linked = None
        calls = []

        def links(self):
            return [c for c in self.calls if c[:2] in (("plugin", "link"), ("plugin", "unlink"))]

    p = Plugins()

    def call(session, *args, check=True, timeout=30):
        if args[:1] != ("plugin",):
            return real(session, *args, check=check, timeout=timeout)
        p.calls.append(args)
        if args[:2] == ("plugin", "list"):
            return f"- {setup.PLUGIN_ID} 0.0.0 [local:{p.linked}]" if p.linked else ""
        if args[:2] == ("plugin", "link"):
            p.linked = args[2]
        if args[:2] == ("plugin", "unlink"):
            p.linked = None
        return ""
    monkeypatch.setattr(herdr, "call", call)
    return p


def make_release(tag):
    target = compact.releases_dir() / tag
    (target / "bin").mkdir(parents=True)
    (target / "plugin").mkdir()
    return target


def daemon_runs(root, monkeypatch):
    """Install the daemon's launchd plist naming `root`'s launcher, as `hk compact install` run from `root` does."""
    monkeypatch.setattr(compact.config_mod, "hk_binary", lambda: str(root / "bin" / "herdr-kit"))
    compact.plist_path().parent.mkdir(parents=True, exist_ok=True)
    compact.plist_path().write_text(compact.render_plist())


def doctor_check(capsys, fix=False):
    doctor.run(fix=fix, as_json=True)
    report = json.loads(capsys.readouterr().out)
    return {c["id"]: c for c in report["checks"]}["herdr_plugin"]


# --- only a checkout: the running code, as before -------------------------------------------------------------

def test_without_a_daemon_the_target_is_the_running_code(plugins):
    target, why = setup.plugin_target()
    assert target.resolve() == CHECKOUT_PLUGIN and str(ROOT) in why
    assert setup.plugin_status() == "missing"
    assert setup.ensure_plugin_linked(quiet=True) is True
    assert plugins.links() == [("plugin", "link", str(target))]
    assert setup.plugin_status() == "linked"


def test_a_daemon_from_the_checkout_keeps_the_running_code(plugins, monkeypatch):
    daemon_runs(ROOT, monkeypatch)
    assert setup.plugin_target()[0].resolve() == CHECKOUT_PLUGIN


def test_a_daemon_outside_the_releases_folder_keeps_the_running_code(plugins, monkeypatch, home):
    other = home / "other-checkout"
    (other / "plugin").mkdir(parents=True)
    daemon_runs(other, monkeypatch)
    assert setup.plugin_target()[0].resolve() == CHECKOUT_PLUGIN


def test_doctor_from_the_checkout_without_a_daemon(plugins, capsys):
    plugins.linked = str(ROOT / "plugin")
    c = doctor_check(capsys)
    assert c["state"] == "ok" and str(ROOT / "plugin") in c["what"]


# --- the daemon runs a release: the plugin follows it ------------------------------------------------------------

def test_with_the_daemon_from_a_release_the_target_is_that_release(plugins, monkeypatch):
    rel = make_release("v0.10.0")
    daemon_runs(rel, monkeypatch)
    target, why = setup.plugin_target()
    assert target == (rel / "plugin").resolve() and "v0.10.0" in why and "daemon" in why


def test_doctor_from_the_checkout_accepts_the_link_to_the_daemons_release(plugins, monkeypatch, capsys):
    rel = make_release("v0.10.0")
    daemon_runs(rel, monkeypatch)
    plugins.linked = str(rel / "plugin")
    c = doctor_check(capsys)
    assert c["state"] == "ok" and "v0.10.0" in c["what"]
    assert plugins.links() == []


def test_doctor_names_the_expected_target_and_why(plugins, monkeypatch, capsys):
    rel = make_release("v0.10.0")
    daemon_runs(rel, monkeypatch)
    plugins.linked = str(ROOT / "plugin")
    c = doctor_check(capsys)
    assert c["state"] == "fail"
    assert str((rel / "plugin").resolve()) in c["what"] and "the compact daemon runs release v0.10.0" in c["what"]


def test_doctor_fix_links_the_release_not_the_checkout(plugins, monkeypatch, capsys):
    rel = make_release("v0.10.0")
    daemon_runs(rel, monkeypatch)
    plugins.linked = str(ROOT / "plugin")
    c = doctor_check(capsys, fix=True)
    assert c["state"] == "ok"
    assert plugins.links() == [("plugin", "unlink", "herdr-kit"), ("plugin", "link", str((rel / "plugin").resolve()))]


def test_post_update_links_the_release_not_the_checkout(plugins, monkeypatch):
    rel = make_release("v0.10.0")
    daemon_runs(rel, monkeypatch)
    plugins.linked = str(rel / "plugin")
    update.post_update("0.10.0")
    assert plugins.links() == []                                    # the checkout's update leaves the release linked
    plugins.linked = None
    update.post_update("0.10.0")
    assert plugins.links() == [("plugin", "link", str((rel / "plugin").resolve()))]


def test_a_pruned_release_falls_back_to_the_running_code(plugins, monkeypatch):
    rel = make_release("v0.10.0")
    daemon_runs(rel, monkeypatch)
    (rel / "plugin").rmdir()
    assert setup.plugin_target()[0].resolve() == CHECKOUT_PLUGIN


# --- installing a newer release: the link follows it ---------------------------------------------------------------

def releasable(tag, monkeypatch):
    """A release folder whose launcher accepts the config and, on `compact install`, writes the daemon's plist naming
    itself (as the real launcher does); verify_release points at it."""
    target = make_release(tag)
    monkeypatch.setattr(compact.config_mod, "hk_binary", lambda: str(target / "bin" / "herdr-kit"))
    plist = target / "daemon.plist"
    plist.write_text(compact.render_plist())
    launcher = target / "bin" / "herdr-kit"
    launcher.write_text(f'#!/bin/sh\n[ "$2" = install ] && mkdir -p "{compact.launch_agents_dir()}" '
                        f'&& cp "{plist}" "{compact.plist_path()}"\nexit 0\n')
    launcher.chmod(0o755)
    monkeypatch.setattr(compact, "verify_release", lambda t: (target, "abc123"))
    return target


def test_installing_a_newer_release_moves_the_link_and_the_target(plugins, monkeypatch, capsys):
    old = make_release("v0.10.0")
    daemon_runs(old, monkeypatch)
    plugins.linked = str(old / "plugin")
    new = releasable("v0.10.1", monkeypatch)
    compact.install_release("v0.10.1")
    want = str((new / "plugin").resolve())
    assert plugins.links() == [("plugin", "unlink", "herdr-kit"), ("plugin", "link", want)]
    assert setup.plugin_target()[0] == (new / "plugin").resolve()
    assert setup.plugin_status() == "linked"
    assert f"Herdr plugin herdr-kit linked to {want}" in capsys.readouterr().out
