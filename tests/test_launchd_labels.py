# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The launchd labels of the compact daemon and its watchdog: today's labels, and the move from an earlier release's
labels (another reverse-DNS prefix, same `.herdr-kit.compact` ending). Hermetic: a fake `launchctl` on PATH keeps
the loaded labels in a folder, and HOME is a temporary folder."""
import json
import plistlib

import pytest

from herdr_kit import compact, config, doctor

OLD = "org.example.herdr-kit.compact"           # an earlier release's label (neutral stand-in)
OLD_WATCHDOG = OLD + ".watchdog"
NEW, NEW_WATCHDOG = compact.LABEL, compact.WATCHDOG_LABEL


@pytest.fixture
def launchd(home, fake_herdr, monkeypatch, tmp_path):
    """A fake launchctl: `bootstrap` loads the plist's label (named after the file), `bootout` unloads it, `print`
    says running for a loaded label. Labels in `fail` always refuse to bootstrap; `flaky` ones refuse a few times."""
    monkeypatch.setattr(compact.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(compact, "BOOTSTRAP_DELAYS", (0, 0, 0, 0), raising=False)   # five tries, no waiting
    state, stubs, flaky = tmp_path / "launchd", tmp_path / "stubs", tmp_path / "flaky"
    flaky.mkdir()
    state.mkdir()
    stubs.mkdir()
    calls = tmp_path / "launchctl.log"
    fail = tmp_path / "fail"
    fail.write_text("")
    (stubs / "launchctl").write_text(f"""#!/bin/sh
echo "$*" >> {calls}
case "$1" in
  print) l=${{2##*/}}; [ -f "{state}/$l" ] && {{ echo "state = running"; exit 0; }}; exit 113;;
  bootout) l=${{2##*/}}; [ -f "{state}/$l" ] || exit 3; rm "{state}/$l";;
  bootstrap) l=$(basename "$3" .plist); n=$(cat "{flaky}/$l" 2>/dev/null || echo 0)
    [ "$n" -gt 0 ] && {{ echo $((n - 1)) > "{flaky}/$l"; echo "Bootstrap failed: 5" >&2; exit 5; }}
    grep -qx "$l" {fail} && {{ echo "Bootstrap failed: 5" >&2; exit 5; }}; touch "{state}/$l";;
esac
exit 0
""")
    (stubs / "launchctl").chmod(0o755)
    monkeypatch.setenv("PATH", f"{stubs}:/usr/bin:/bin")

    class Launchd:
        dir = compact.launch_agents_dir()

        def loaded(self):
            return sorted(p.name for p in state.iterdir())

        def calls(self):
            return calls.read_text().splitlines() if calls.exists() else []

        def fail(self, *labels):
            fail.write_text("".join(f"{x}\n" for x in labels))

        def flaky(self, label, times):
            (flaky / label).write_text(f"{times}\n")

        def agent(self, label, root, load=True):
            """An installed agent: its plist runs `root`/bin/herdr-kit; loaded unless load=False."""
            self.dir.mkdir(parents=True, exist_ok=True)
            path = self.dir / f"{label}.plist"
            args = [str(root / "bin" / "herdr-kit"), "compact", "watchdog" if label.endswith(".watchdog") else "run"]
            path.write_bytes(plistlib.dumps({"Label": label, "ProgramArguments": args}))
            if load:
                (state / label).touch()
            return path
    return Launchd()


def backups():
    d = config.backup_dir()
    return sorted(p.name for p in d.iterdir()) if d.is_dir() else []


def test_todays_labels_are_neutral_and_share_the_suffix():
    assert NEW.endswith(compact.LABEL_SUFFIX) and NEW_WATCHDOG == NEW + ".watchdog"
    assert compact.render_plist().count(f"<string>{NEW}</string>") == 1


def test_install_moves_the_agents_of_an_earlier_label(launchd, home):
    old_root = home / "releases" / "v0.9.9"
    launchd.agent(OLD, old_root)
    launchd.agent(OLD_WATCHDOG, old_root)
    (launchd.dir / "com.example.other.plist").write_bytes(plistlib.dumps({"Label": "com.example.other"}))   # not ours
    assert compact.daemon_labels() == [OLD] and compact.service_state() == "running"
    assert compact.service_root() == old_root                           # read under the earlier label until moved
    compact.install()
    assert launchd.loaded() == [NEW, NEW_WATCHDOG]
    assert sorted(p.name for p in launchd.dir.iterdir()) == ["com.example.other.plist", f"{NEW}.plist",
                                                             f"{NEW_WATCHDOG}.plist"]
    calls = launchd.calls()
    assert calls.index(f"bootout gui/{compact.os.getuid()}/{OLD}") < next(
        i for i, c in enumerate(calls) if c.startswith("bootstrap") and NEW in c)   # never two daemons at once
    saved = backups()
    assert len(saved) == 2 and all(n.startswith((f"{OLD}.plist.", f"{OLD_WATCHDOG}.plist.")) for n in saved)
    assert plistlib.loads((config.backup_dir() / saved[0]).read_bytes())["Label"] in (OLD, OLD_WATCHDOG)
    log = [json.loads(x) for x in compact.log_path().read_text().splitlines()]
    assert [e["action"] for e in log] == ["service_label_retired"] * 2
    assert compact.daemon_labels() == [NEW] and compact.service_state() == "running"


def test_install_again_changes_nothing_else(launchd):
    compact.install()
    compact.install()
    assert launchd.loaded() == [NEW, NEW_WATCHDOG] and backups() == []


def test_a_failed_bootstrap_restores_the_earlier_agents(launchd, home):
    old_root = home / "releases" / "v0.9.9"
    launchd.agent(OLD, old_root)
    launchd.agent(OLD_WATCHDOG, old_root)
    launchd.fail(NEW)
    with pytest.raises(SystemExit) as e:
        compact.install()
    assert "earlier agents are restored" in str(e.value.code)
    assert launchd.loaded() == [OLD, OLD_WATCHDOG]
    assert sorted(p.name for p in launchd.dir.iterdir()) == [f"{OLD}.plist", f"{OLD_WATCHDOG}.plist"]


@pytest.mark.parametrize("label", [NEW, NEW_WATCHDOG])
def test_a_bootstrap_refused_right_after_bootout_is_tried_again(launchd, home, label):
    """launchd answers error 5 while the agent it just booted out is still being torn down."""
    launchd.agent(label, home / "releases" / "v0.9.9")
    launchd.flaky(label, 2)
    compact.install()
    assert launchd.loaded() == [NEW, NEW_WATCHDOG]


def test_a_failed_bootstrap_puts_the_running_release_back(launchd, home, capsys):
    path = launchd.agent(NEW, home / "releases" / "v0.9.9")
    before = path.read_bytes()
    launchd.flaky(NEW, 5)                                   # every try of the new plist, not of the old one
    with pytest.raises(SystemExit) as e:
        compact.install()
    assert "the previous daemon is restored" in str(e.value.code)
    assert path.read_bytes() == before and launchd.loaded() == [NEW]


def test_a_previous_daemon_that_does_not_load_again_is_not_called_restored(launchd, home):
    path = launchd.agent(NEW, home / "releases" / "v0.9.9")
    before = path.read_bytes()
    launchd.fail(NEW)
    with pytest.raises(SystemExit) as e:
        compact.install()
    assert "restored" not in str(e.value.code) and str(path) in str(e.value.code)
    assert path.read_bytes() == before                      # launchd loads it at the next login


def test_a_failed_first_install_keeps_the_plist(launchd):
    launchd.fail(NEW)
    with pytest.raises(SystemExit) as e:
        compact.install()
    path = launchd.dir / f"{NEW}.plist"
    assert path.exists() and str(path) in str(e.value.code)


def test_restoring_an_earlier_agent_is_tried_again_too(launchd, home):
    old_root = home / "releases" / "v0.9.9"
    launchd.agent(OLD, old_root)
    launchd.agent(OLD_WATCHDOG, old_root)
    launchd.fail(NEW)
    launchd.flaky(OLD, 2)
    with pytest.raises(SystemExit):
        compact.install()
    assert launchd.loaded() == [OLD, OLD_WATCHDOG]


def test_two_daemons_are_a_watchdog_alarm_and_a_doctor_warning(launchd, home, write_config):
    write_config("[compact]\nenabled = true\n")
    cfg = config.load()
    compact.heartbeat(True)
    assert compact.watchdog_check(cfg)[0] == ""
    launchd.agent(NEW, home / "releases" / "v1.0.0")
    launchd.agent(OLD, home / "releases" / "v0.9.9")
    assert compact.daemon_labels() == [NEW, OLD]
    kind, text = compact.watchdog_check(cfg)
    assert kind == "two_daemons" and OLD in text and NEW in text
    seen = []
    doctor.compact_checks(cfg, False, lambda state, what, hint="", id=None, unlocks=None, **k: seen.append((id, state, what)))
    warn = [what for id_, state, what in seen if id_ == "compact_labels"]
    assert warn == [f"compact service: two daemons installed ({NEW} running, {OLD} running); only one can run "
                    "(the daemon lock)"]


def test_doctor_names_an_agent_still_under_an_earlier_label(launchd, home, write_config):
    write_config("[compact]\nenabled = true\n")
    launchd.agent(OLD, home / "releases" / "v0.9.9")
    seen = []
    doctor.compact_checks(config.load(), False, lambda state, what, hint="", id=None, unlocks=None, **k: seen.append((id, what, hint)))
    assert [(w, h) for i, w, h in seen if i == "compact_labels"] == [
        (f"compact service: installed under an earlier label ({OLD})",
         f"hk compact install (or install --release <tag>) moves it to {NEW}")]


def release(home, tag, label):
    """A fake release folder whose launcher accepts the config and installs its agents under `label`."""
    target = home / ".local" / "share" / "herdr-kit" / "releases" / tag
    (target / "bin").mkdir(parents=True)
    plists = compact.launch_agents_dir()
    body = ""
    for lab, kind in ((label, "run"), (label + ".watchdog", "watchdog")):
        xml = plistlib.dumps({"Label": lab, "ProgramArguments": [str(target / "bin" / "herdr-kit"), "compact", kind]})
        body += f"""
  /usr/bin/printf '%s' '{xml.decode()}' > {plists}/{lab}.plist
  launchctl bootout gui/$(id -u)/{lab}; launchctl bootstrap gui/$(id -u) {plists}/{lab}.plist"""
    (target / "bin" / "herdr-kit").write_text(f"""#!/bin/sh
if [ "$*" = "compact install" ]; then mkdir -p {plists}{body}
fi
exit 0
""")
    (target / "bin" / "herdr-kit").chmod(0o755)
    return target


def test_going_back_to_a_release_with_an_earlier_label_keeps_only_its_daemon(launchd, home, monkeypatch):
    """Rollback: the earlier release installs under its own label and knows nothing of today's, so the release
    switch retires today's agents once the earlier ones are installed (with a backup)."""
    launchd.agent(NEW, home / "releases" / "v1.0.0")
    launchd.agent(NEW_WATCHDOG, home / "releases" / "v1.0.0")
    target = release(home, "v0.9.9", OLD)
    monkeypatch.setattr(compact, "verify_release", lambda tag: (target, "abc123"))
    compact.install_release("v0.9.9")
    assert launchd.loaded() == [OLD, OLD_WATCHDOG]
    assert sorted(p.name for p in launchd.dir.iterdir()) == [f"{OLD}.plist", f"{OLD_WATCHDOG}.plist"]
    assert len(backups()) == 2 and compact.service_root() == target


def test_going_forward_to_a_release_with_todays_label_moves_the_earlier_one(launchd, home, monkeypatch):
    launchd.agent(OLD, home / "releases" / "v0.9.9")
    launchd.agent(OLD_WATCHDOG, home / "releases" / "v0.9.9")
    target = release(home, "v1.0.0", NEW)          # stands in for a release that moves the label itself
    monkeypatch.setattr(compact, "verify_release", lambda tag: (target, "abc123"))
    compact.install_release("v1.0.0")
    assert launchd.loaded() == [NEW, NEW_WATCHDOG] and compact.daemon_labels() == [NEW]


def test_a_release_that_installs_nothing_leaves_the_running_daemon_alone(launchd, home, monkeypatch):
    launchd.agent(NEW, home / "releases" / "v1.0.0")
    target = home / "empty-release"
    (target / "bin").mkdir(parents=True)
    (target / "bin" / "herdr-kit").write_text("#!/bin/sh\nexit 0\n")
    (target / "bin" / "herdr-kit").chmod(0o755)
    monkeypatch.setattr(compact, "verify_release", lambda tag: (target, "abc123"))
    compact.install_release("v9.9.9")
    assert launchd.loaded() == [NEW] and backups() == []


def test_uninstall_removes_earlier_labels_too(launchd, home):
    launchd.agent(OLD, home / "releases" / "v0.9.9")
    launchd.agent(NEW, home / "releases" / "v1.0.0")
    compact.uninstall()
    assert launchd.loaded() == [] and not list(launchd.dir.glob("*.plist"))


def test_no_launch_agents_folder_means_no_labels(home, monkeypatch):
    monkeypatch.setattr(compact.platform, "system", lambda: "Darwin")
    assert compact.service_plists() == {} and compact.daemon_labels() == [] and compact.service_root() is None


def test_a_plist_python_cannot_parse_does_not_stop_hk(launchd, tmp_path):
    """launchd accepts a bare `&` in another program's plist; plistlib raises ExpatError on it (not a ValueError)."""
    launchd.dir.mkdir(parents=True, exist_ok=True)
    bad = ('<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0"><dict>\n'
           '<key>Label</key><string>com.example.other</string>\n'
           '<key>ProgramArguments</key><array><string>sh</string><string>-c</string>'
           '<string>git fetch && git merge --ff-only</string></array>\n</dict></plist>\n')
    (launchd.dir / "com.example.other.plist").write_text(bad)
    launchd.agent(NEW, tmp_path / "rel")
    assert compact.plist_label(launchd.dir / "com.example.other.plist") == "com.example.other"
    assert compact.daemon_labels() == [NEW]
    (launchd.dir / "broken.plist").write_text("<plist><dict><key>Label")       # no label at all
    assert compact.plist_label(launchd.dir / "broken.plist") is None
    assert compact.daemon_labels() == [NEW]
