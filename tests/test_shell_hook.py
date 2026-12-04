# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The shell hook block in a person's rc file: what a rewrite keeps, which hooks count as another folder's, what
`hk doctor` and `hk uninstall` say about it, and the copies kept of the rc file."""

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from herdr_kit import cli, doctor, setup

HERE = setup.ROOT / "bin" / "herdr-kit"
B, E = setup.RC_BEGIN, setup.RC_END
ABOVE, BELOW = "export A=1\n\n", "alias b=true\n"
NOT_ROOT = pytest.mark.skipif(os.geteuid() == 0, reason="root writes a read-only file")


def hook(command, extra=""):
    return f'{B}\n{extra}eval "$("{command}" shell-init zsh)"\n{E}\n'


@pytest.fixture
def rc(home, write_config, monkeypatch):
    """The .zshrc of a throwaway ZDOTDIR on a machine with a config."""
    zdot = home / "zdot"
    zdot.mkdir()
    monkeypatch.setenv("ZDOTDIR", str(zdot))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    write_config('version = 1\n[defaults]\nagent = "none"\n[features]\nkeybindings = false\nnotifications = false\n'
                 'ci_status = false\n')
    path = zdot / ".zshrc"
    assert setup.rc_file() == (path, "zsh")      # never the rc file of whoever runs the tests
    return path


@pytest.fixture
def old(home):
    """The command of a herdr-kit folder that is not this one."""
    return home / "releases" / "herdr-kit-0.0.1" / "bin" / "herdr-kit"


def copies(rc):
    return sorted(rc.parent.glob(".zshrc.bak-herdr-kit-*"))


# --- what a rewrite keeps, and which hooks count ------------------------------------------------------

@pytest.mark.parametrize("written", ['"{}"', "{}"], ids=["quoted", "bare"])
def test_repointing_changes_only_the_command_and_keeps_the_lines_of_the_block(rc, old, written):
    def block(command):
        return f'{B}\nexport MINE=1\n  eval "$({command} shell-init zsh)" # why\nalias k=hk\n{E}\n'
    rc.write_text(ABOVE + block(written.format(old)) + BELOW)
    assert setup.install_rc() == rc
    assert rc.read_text() == ABOVE + block(f'"{HERE}"') + BELOW
    assert setup.rc_stale() is None and setup.install_rc() is None


def test_a_block_that_names_this_folder_is_not_rewritten_for_another_command_in_it(rc, old):
    text = hook(HERE, f'false && eval "$("{old}" shell-init zsh)"\n')
    rc.write_text(text)
    assert setup.rc_stale() is None and setup.install_rc() is None
    assert rc.read_text() == text


OTHER_TOOLS = 'eval "$(starship shell-init zsh)"\neval "$(wt shell-init)"\n'


def test_the_shell_init_lines_of_other_tools_in_the_block_are_left_alone(rc, old):
    rc.write_text(hook(old, OTHER_TOOLS))
    assert setup.rc_stale() == str(old.parent.parent)
    assert setup.install_rc() == rc
    assert rc.read_text() == hook(HERE, OTHER_TOOLS)
    assert setup.rc_stale() is None and setup.install_rc() is None


def test_a_block_with_only_other_tools_beside_each_other_has_no_stale_hook(rc):
    text = f"{B}\n{OTHER_TOOLS}{E}\n"
    rc.write_text(text)
    assert setup.rc_stale() is None and setup.install_rc() is None


def test_a_hook_under_another_name_alone_in_its_block_is_still_pointed_here(home, rc):
    rc.write_text(hook(home / "tools" / "my-herdr"))
    assert setup.rc_stale() == str(home / "tools" / "my-herdr")
    assert setup.install_rc() == rc and rc.read_text() == hook(HERE)


def test_a_marker_with_a_note_around_lines_that_run_no_shell_init_is_no_block(rc):
    text = f"{B}\nexport KEEP=1\n{E} was removed from here by hand\n"
    rc.write_text(text)
    assert not setup.rc_installed() and setup.remove_rc() == [] and rc.read_text() == text


def test_a_block_that_runs_no_shell_init_is_not_rewritten(rc):
    text = f"{B}\n# off for now\n{E}\n"
    rc.write_text(text)
    assert setup.install_rc() is None and rc.read_text() == text


@pytest.mark.parametrize("quote", ["", '"'], ids=["bare", "quoted"])
def test_a_name_that_path_resolves_to_this_folder_is_not_stale(home, rc, monkeypatch, quote):
    bindir = home / "pathbin"
    bindir.mkdir()
    (bindir / "herdr-kit").symlink_to(HERE)
    rc.write_text(f'{B}\neval "$({quote}herdr-kit{quote} shell-init zsh)"\n{E}\n')
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}/usr/bin{os.pathsep}/bin")
    assert setup.rc_stale() is None and setup.install_rc() is None
    monkeypatch.setenv("PATH", f"/usr/bin{os.pathsep}/bin")              # not found on PATH: not this folder
    assert setup.rc_stale() == "herdr-kit"


def test_a_relative_path_never_names_this_folder(rc, monkeypatch):
    monkeypatch.chdir(setup.ROOT)
    rc.write_text(hook("bin/herdr-kit"))
    assert setup.rc_stale() == "bin/herdr-kit"


def test_a_stale_block_after_a_current_one_is_reported_and_only_it_is_rewritten(rc, old):
    current, stale = hook(HERE), hook(old)
    rc.write_text(current + "export BETWEEN=1\n" + stale)
    assert setup.rc_stale() == str(old.parent.parent)
    assert setup.install_rc() == rc
    assert rc.read_text() == current + "export BETWEEN=1\n" + hook(HERE)
    assert setup.rc_stale() is None


@pytest.mark.parametrize("begin, end", [(f"{B} (mine)", E), (B, f"{E}  # added by hand"), (f"  {B}\tnote", f"{E} note")],
                         ids=["note on the begin line", "note on the end line", "both"])
def test_a_marker_with_a_note_after_it_is_still_a_marker(rc, old, begin, end):
    block = f'{begin}\neval "$("{old}" shell-init zsh)"\n{end}\n'
    rc.write_text(ABOVE + block)
    assert setup.rc_installed() and setup.rc_stale() == str(old.parent.parent)
    assert setup.install_rc() == rc
    assert rc.read_text() == ABOVE + block.replace(str(old), str(HERE))      # one block, the note kept
    assert setup.remove_rc() == [rc] and rc.read_text() == "export A=1\n"


@pytest.mark.parametrize("name", ["we$ird", "a`b", 'say"so', r"a\\b", r"a\d", "x$(true)"])
def test_the_shell_reads_the_folder_of_the_hook_as_it_is(home, rc, monkeypatch, name):
    monkeypatch.setattr(setup, "ROOT", home / name)
    line = setup.rc_snippet("zsh").splitlines()[1]
    word = line[len('eval "$('):-len(' shell-init zsh)"')]
    read = subprocess.run(["/bin/sh", "-c", f"printf %s {word}"], capture_output=True, text=True, check=True,
                          env={"HOME": str(home), "PATH": "/usr/bin:/bin"}).stdout
    assert read == str(home / name / "bin" / "herdr-kit")
    rc.write_text(setup.rc_snippet("zsh"))
    assert setup.rc_stale() is None and setup.install_rc() is None


# --- doctor and uninstall -----------------------------------------------------------------------------

def doctor_hook_row(capsys, fix=False):
    capsys.readouterr()
    doctor.run(fix=fix, as_json=True)
    return {c["id"]: c for c in json.loads(capsys.readouterr().out)["checks"]}["shell_hook"]


def test_doctor_warns_about_a_hook_of_another_folder_and_leaves_it(rc, old, capsys):
    text = hook(old)
    rc.write_text(text)
    for fix in (False, True):
        row = doctor_hook_row(capsys, fix)
        assert row["state"] == "warn" and "~/releases/herdr-kit-0.0.1" in row["what"], row
        assert "herdr-kit init" in row["fix"], row
    assert rc.read_text() == text and copies(rc) == []


def test_doctor_fix_adds_a_missing_hook_and_reports_it_as_there(rc, capsys):
    rc.write_text(ABOVE)
    assert doctor_hook_row(capsys, fix=True)["state"] == "ok"
    assert setup.rc_installed()


# --- the `hk` command: a shell without the rc file's functions (an agent's shell whose snapshot failed) ---------

def executable(path, text="#!/bin/sh\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


@pytest.fixture
def user_bin(rc, home, monkeypatch):
    """~/.local/bin holding the `herdr-kit` command (a link to a copy), alone on PATH with the system folders."""
    copy = executable(home / "copy" / "bin" / "herdr-kit")
    ubin = home / ".local" / "bin"
    ubin.mkdir(parents=True)
    (ubin / "herdr-kit").symlink_to(copy)
    monkeypatch.setenv("PATH", f"{ubin}:/usr/bin:/bin")
    return SimpleNamespace(dir=ubin, copy=copy)


def hk_row(capsys, fix=False):
    capsys.readouterr()
    doctor.run(fix=fix, as_json=True)
    return {c["id"]: c for c in json.loads(capsys.readouterr().out)["checks"]}.get("hk_command")


def test_doctor_reports_a_missing_hk_command_and_fix_links_it(user_bin, capsys):
    row = hk_row(capsys)
    assert row["state"] == "warn" and "herdr-kit doctor --fix" in row["fix"], row
    assert not (user_bin.dir / "hk").exists()
    assert hk_row(capsys, fix=True)["state"] == "ok"
    assert os.readlink(user_bin.dir / "hk") == str(user_bin.copy)


def test_fix_links_hk_in_the_users_bin_when_the_shell_hook_put_the_copy_first(user_bin, monkeypatch, capsys):
    """The shell hook puts the copy's bin/ first on PATH, so `herdr-kit` there resolved to the copy and doctor --fix made
    no link; its hint named a link inside the copy, which works only in a shell that read the rc file."""
    monkeypatch.setenv("PATH", f"{user_bin.copy.parent}:{user_bin.dir}:/usr/bin:/bin")
    row = hk_row(capsys)
    assert row["state"] == "warn" and "herdr-kit doctor --fix" in row["fix"], row
    assert str(user_bin.copy.parent / "hk") not in row["fix"], row
    assert hk_row(capsys, fix=True)["state"] == "ok"
    assert os.readlink(user_bin.dir / "hk") == str(user_bin.copy)
    assert not os.path.lexists(user_bin.copy.parent / "hk")


def test_doctor_fix_points_hk_where_herdr_kit_points_not_here(user_bin, capsys):
    hk_row(capsys, fix=True)
    assert Path(os.path.realpath(user_bin.dir / "hk")) == Path(os.path.realpath(user_bin.copy))
    assert Path(os.path.realpath(user_bin.dir / "hk")) != Path(os.path.realpath(HERE))


def test_an_hk_command_of_herdr_kit_is_ok(user_bin, capsys):
    (user_bin.dir / "hk").symlink_to(user_bin.copy)
    row = hk_row(capsys)
    assert row["state"] == "ok" and str(user_bin.dir / "hk") in row["what"], row


def test_another_hk_is_reported_and_left(user_bin, home, monkeypatch, capsys):
    other = executable(home / "tools" / "hk", "#!/bin/sh\necho git hooks\n")
    monkeypatch.setenv("PATH", f"{other.parent}:{user_bin.dir}:/usr/bin:/bin")
    for fix in (False, True):
        row = hk_row(capsys, fix)
        assert row["state"] == "warn" and str(other) in row["what"], row
        assert "short_alias = false" in row["fix"], row
    assert not (user_bin.dir / "hk").exists() and other.read_text() == "#!/bin/sh\necho git hooks\n"


@pytest.mark.parametrize("old_exists", [True, False], ids=["old-copy", "deleted-copy"])
def test_an_hk_link_of_another_copy_is_reported_and_fix_moves_it(user_bin, home, capsys, old_exists):
    """After an install moved `herdr-kit` to another folder, `hk` still ran the old copy, or nothing once it was gone."""
    old = home / "old" / "bin" / "herdr-kit"
    if old_exists:
        executable(old)
    (user_bin.dir / "hk").symlink_to(old)
    row = hk_row(capsys)
    assert row["state"] == "warn" and str(old) in row["what"] and "herdr-kit doctor --fix" in row["fix"], row
    assert hk_row(capsys, fix=True)["state"] == "ok"
    assert os.readlink(user_bin.dir / "hk") == str(user_bin.copy)
    assert not old_exists or old.exists()


def test_the_hint_for_another_hk_never_says_to_remove_it(user_bin, home, monkeypatch, capsys):
    other = executable(home / "tools" / "hk")
    monkeypatch.setenv("PATH", f"{other.parent}:{user_bin.dir}:/usr/bin:/bin")
    row = hk_row(capsys)
    assert "remove" not in row["fix"] and "rename" in row["fix"], row


def test_uninstall_removes_the_hk_link_and_keeps_another_hk(rc, fake_herdr, home, capsys):
    ubin = home / ".local" / "bin"
    ubin.mkdir(parents=True)
    (ubin / "herdr-kit").symlink_to(HERE)
    (ubin / "hk").symlink_to(HERE)
    cli.main(["uninstall", "--yes"])
    assert not os.path.lexists(ubin / "hk") and f"removed {ubin / 'hk'}" in capsys.readouterr().out
    executable(ubin / "hk", "#!/bin/sh\necho git hooks\n")
    cli.main(["uninstall", "--yes"])
    assert (ubin / "hk").read_text() == "#!/bin/sh\necho git hooks\n"


def test_no_link_outside_the_users_bin(rc, home, monkeypatch, capsys):
    elsewhere = executable(home / "opt" / "bin" / "herdr-kit")
    monkeypatch.setenv("PATH", f"{elsewhere.parent}:/usr/bin:/bin")
    row = hk_row(capsys, fix=True)
    assert row["state"] == "warn" and f"ln -s {elsewhere} {elsewhere.parent / 'hk'}" in row["fix"], row
    assert not (elsewhere.parent / "hk").exists() and not (home / ".local" / "bin" / "hk").exists()


def test_no_row_without_the_short_alias(user_bin, write_config, capsys):
    write_config('version = 1\n[defaults]\nagent = "none"\n[features]\nkeybindings = false\nnotifications = false\n'
                 'ci_status = false\n[shell]\nshort_alias = false\n')
    assert hk_row(capsys, fix=True) is None
    assert not (user_bin.dir / "hk").exists()


@NOT_ROOT
def test_doctor_fix_says_when_it_cannot_write_the_rc_file_and_goes_on(rc, capsys):
    rc.write_text(ABOVE)
    rc.chmod(0o400)
    row = doctor_hook_row(capsys, fix=True)
    assert row["state"] == "warn" and "could not write" in row["what"] and "Permission denied" in row["what"], row
    assert rc.read_text() == ABOVE and copies(rc) == []


@NOT_ROOT
def test_uninstall_says_which_rc_file_it_could_not_write_and_goes_on(rc, fake_herdr, capsys):
    text = hook(HERE)
    rc.write_text(text)
    rc.chmod(0o400)
    with pytest.raises(SystemExit) as stopped:
        cli.main(["uninstall", "--yes"])
    assert stopped.value.code == 1
    out = capsys.readouterr().out
    assert any("could not remove the shell hook" in line and ".zshrc" in line for line in out.splitlines()), out
    assert "removed shell hook" not in out and "left in place: your config" in out, out
    assert rc.read_text() == text and copies(rc) == []


# --- copies of the rc file ----------------------------------------------------------------------------

def test_removing_the_hook_keeps_a_copy_of_the_rc_file(rc):
    text = ABOVE + hook(HERE)
    rc.write_text(text)
    assert setup.remove_rc() == [rc]
    assert [c.read_text() for c in copies(rc)] == [text]


def test_two_writes_in_one_second_keep_both_copies(rc, old, monkeypatch):
    monkeypatch.setattr(setup.time, "strftime", lambda fmt: "20260101000000")
    first = ABOVE + hook(old)
    rc.write_text(first)
    assert setup.install_rc() == rc
    second = rc.read_text()
    assert setup.remove_rc() == [rc]
    assert sorted(c.read_text() for c in copies(rc)) == sorted([first, second])


def test_a_write_that_broke_the_rc_file_keeps_the_copy(rc, old, monkeypatch):
    text = ABOVE + hook(old)
    rc.write_text(text)
    whole = Path.write_text

    def half(self, data, *a, **kw):
        if self != rc:
            return whole(self, data, *a, **kw)
        whole(self, data[:5])
        raise OSError(28, "No space left on device", str(self))
    monkeypatch.setattr(Path, "write_text", half)
    with pytest.raises(OSError):
        setup.install_rc()
    assert [c.read_text() for c in copies(rc)] == [text]
