# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The config dir stays syncable: backups go to the state dir, exercise cases to the data dir (the old
location is still read), the HQ workspace keeps its path unless [hq] path moves it, and doctor names what
is left in the config dir without moving or deleting anything."""
import json
import os
import stat

import pytest

from herdr_kit import config, doctor, rollout, wizard
from test_doctor import env  # noqa: F401  (fixture)


def test_dirs_follow_xdg(home):
    assert config.config_dir() == home / ".config" / "herdr-kit"
    assert config.state_dir() == home / ".local" / "state" / "herdr-kit"
    assert config.data_dir() == home / ".local" / "share" / "herdr-kit"
    assert config.backup_dir() == config.state_dir() / "backups"


def test_dirs_default_without_xdg_vars(home, monkeypatch):
    for k in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME"):
        monkeypatch.delenv(k, raising=False)
    assert config.config_dir() == home / ".config" / "herdr-kit"
    assert config.state_dir() == home / ".local" / "state" / "herdr-kit"
    assert config.data_dir() == home / ".local" / "share" / "herdr-kit"


def test_backup_goes_to_the_state_dir_not_the_config_dir(home, write_config):
    path = write_config("version = 1\n")
    first = config.backup(path)
    second = config.backup(path)
    assert first.parent == config.backup_dir() and first.name.startswith("config.toml.bak-")
    assert second != first and second.read_text() == "version = 1\n"
    assert path.read_text() == "version = 1\n"                 # the original stays
    assert config.legacy_backups() == []                         # nothing new next to the config


def test_wizard_overwrite_keeps_the_backup_in_the_state_dir(home, write_config, monkeypatch):
    path = write_config("version = 1\n# mine\n")
    answers = iter([False, True])                                # do not keep it; overwrite it
    monkeypatch.setattr(wizard.Prompter, "confirm", lambda self, q, d=None: next(answers))
    monkeypatch.setattr(wizard, "detect_agents", lambda: (_ for _ in ()).throw(SystemExit(0)))
    try:
        wizard.run()
    except SystemExit:
        pass
    kept = list(config.backup_dir().glob("config.toml.bak-*"))
    assert len(kept) == 1 and "# mine" in kept[0].read_text()
    assert not path.exists() and config.legacy_backups() == []


def test_legacy_backups_are_listed_never_moved(home, write_config):
    write_config("version = 1\n")
    old = config.config_dir() / "config.toml.bak-20260101"
    old.write_text("x")
    assert config.legacy_backups() == [old]
    assert old.exists()


def test_hq_dir_default_is_in_the_state_dir(home, write_config):
    # Not the config dir (it syncs) and not the data dir (an install's checkout is there: HQ's agent would read the
    # checkout's CLAUDE.md as its parent folder's).
    write_config("[features]\nhq = true\n")
    assert config.load().hq_dir == home / ".local" / "state" / "herdr-kit" / "hq" == config.default_hq_dir()


def test_hq_dir_in_the_config_dir_stays_where_it_is(home, write_config):
    # Installs before 0.10.6 made it in the config dir; its conversation is tied to the folder, so nothing moves it.
    write_config("[features]\nhq = true\n")
    (home / ".config" / "herdr-kit" / "hq").mkdir()
    assert config.load().hq_dir == home / ".config" / "herdr-kit" / "hq"


def test_hq_dir_can_move_by_config(home, write_config):
    write_config('[features]\nhq = true\n[hq]\npath = "~/.local/share/herdr-kit/hq"\n')
    cfg = config.load()
    assert cfg.hq_dir == home / ".local" / "share" / "herdr-kit" / "hq"
    assert cfg.project("hq").path == str(cfg.hq_dir)


def cases():
    return json.dumps([{"hook": "h.sh", "expect": "deny", "input": {}}])


def test_exercises_read_from_the_old_location(home):
    old = config.config_dir() / "exercises"
    old.mkdir(parents=True)
    (old / "p.json").write_text(cases())
    assert rollout.exercises_path("p@market") == old / "p.json"


def test_exercises_new_location_wins(home):
    old, new = config.config_dir() / "exercises", config.data_dir() / "exercises"
    for d in (old, new):
        d.mkdir(parents=True)
        (d / "p.json").write_text(cases())
    assert rollout.exercises_path("p@market") == new / "p.json"


def test_exercises_missing_points_at_the_new_location(home):
    assert rollout.exercises_path("p") == config.data_dir() / "exercises" / "p.json"


def test_doctor_config_dir_clean_is_ok(env, capsys):  # noqa: F811
    _, by = env.json(capsys)
    assert by["config_dir"]["state"] == "ok" and "syncable" in by["config_dir"]["what"]


def test_doctor_notes_old_backups_hq_and_exercises(env, home, capsys):  # noqa: F811
    env.config("[features]\nhq = true\n")
    d = config.config_dir()
    (d / "config.toml.bak-20260101").write_text("x")
    (d / "hq").mkdir()
    (d / "exercises").mkdir()
    (d / "exercises" / "p.json").write_text(cases())
    code, out = env.run(capsys)
    assert code == 0
    assert "1 old backup(s) in the config dir; can be moved by hand" in out
    assert "is inside the config dir; exclude it from sync" in out and "exercise cases in" in out
    _, by = env.json(capsys)
    assert by["config_dir"]["state"] == "optional"
    assert (d / "config.toml.bak-20260101").exists()            # doctor never moves or deletes


def test_doctor_hq_outside_config_dir_is_not_noted(env, home, capsys):  # noqa: F811
    hq = home / ".local" / "share" / "herdr-kit" / "hq"
    hq.mkdir(parents=True)
    env.config(f'[features]\nhq = true\n[hq]\npath = "{hq}"\n')
    assert doctor.config_dir_extras(config.load()) == []


# --- backups are private, exclusive and durable ---------------------------------------------------------

def _frozen_stamp(monkeypatch):
    monkeypatch.setattr(config.time, "strftime", lambda fmt: "20260101-000000")
    return config.backup_dir() / "config.toml.bak-20260101-000000"


def test_backup_is_0600_from_creation_even_with_umask_0(home, write_config, monkeypatch):
    path = write_config("token = 'x'\n")
    path.chmod(0o644)
    real_open, seen = os.open, []

    def spy(p, flags, mode=0o777, *a, **kw):
        fd = real_open(p, flags, mode, *a, **kw)
        if str(p).startswith(str(config.backup_dir())) and flags & os.O_CREAT:
            seen.append((flags, mode, stat.S_IMODE(os.fstat(fd).st_mode)))
        return fd

    old = os.umask(0)
    try:
        monkeypatch.setattr(config.os, "open", spy)
        dest = config.backup(path)
    finally:
        os.umask(old)
    assert len(seen) == 1
    flags, mode, mode_at_creation = seen[0]
    assert mode == 0o600 and mode_at_creation == 0o600              # no window with a looser mode
    assert flags & os.O_EXCL and flags & os.O_CREAT and flags & os.O_NOFOLLOW
    assert stat.S_IMODE(dest.stat().st_mode) == 0o600               # not the original's 0644


def test_backup_keeps_a_stricter_original_mode(home, write_config):
    path = write_config("version = 1\n")
    path.chmod(0o400)
    dest = config.backup(path)
    assert stat.S_IMODE(dest.stat().st_mode) == 0o400


def test_backup_content_is_identical(home, write_config):
    path = write_config("")
    raw = b"version = 1\n# \xc5\xbc\xc3\xb3\xc5\x82w\n" + bytes(range(256)) * 300
    path.write_bytes(raw)
    assert config.backup(path).read_bytes() == raw


def test_backup_never_overwrites_an_existing_file(home, write_config, monkeypatch):
    path = write_config("version = 1\n")
    taken = _frozen_stamp(monkeypatch)
    taken.parent.mkdir(parents=True)
    taken.write_text("older backup\n")
    dest = config.backup(path)
    assert dest == taken.with_name(taken.name + "-2")
    assert taken.read_text() == "older backup\n" and dest.read_text() == "version = 1\n"


def test_backup_never_follows_a_planted_symlink(home, write_config, monkeypatch):
    path = write_config("token = 'x'\n")
    victim = home / "victim.txt"
    victim.write_text("keep me\n")
    victim.chmod(0o644)
    planted = _frozen_stamp(monkeypatch)
    planted.parent.mkdir(parents=True)
    planted.symlink_to(victim)
    dangling = planted.with_name(planted.name + "-2")
    dangling.symlink_to(home / "does-not-exist")
    dest = config.backup(path)
    assert dest == planted.with_name(planted.name + "-3")
    assert victim.read_text() == "keep me\n" and stat.S_IMODE(victim.stat().st_mode) == 0o644
    assert planted.is_symlink() and dangling.is_symlink() and not (home / "does-not-exist").exists()
    assert dest.read_text() == "token = 'x'\n" and not dest.is_symlink()


def test_backup_is_fsynced_before_it_is_returned(home, write_config, monkeypatch):
    path = write_config("version = 1\n")
    real_open, real_fsync, opened, synced = os.open, os.fsync, {}, []

    def spy_open(p, flags, *a, **kw):
        fd = real_open(p, flags, *a, **kw)
        opened[fd] = str(p)
        return fd

    def spy_fsync(fd):
        synced.append(opened.get(fd))
        return real_fsync(fd)

    monkeypatch.setattr(config.os, "open", spy_open)
    monkeypatch.setattr(config.os, "fsync", spy_fsync)
    dest = config.backup(path)
    assert str(dest) in synced


def test_backup_removes_a_partial_copy_when_the_write_fails(home, write_config, monkeypatch):
    path = write_config("version = 1\n")

    def boom(fd):
        raise OSError("disk full")

    monkeypatch.setattr(config.os, "fsync", boom)
    with pytest.raises(OSError, match="disk full"):
        config.backup(path)
    assert list(config.backup_dir().iterdir()) == []
