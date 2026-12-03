# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk init`: the compact step. A new computer with Claude Code gets the compact service (in dry run unless the
user lets it act); a service already installed is left as it is."""

import io

import pytest

from herdr_kit import compact, config, doctor, plugins, setup, wizard


@pytest.fixture
def quiet_wizard(home, monkeypatch):
    monkeypatch.setattr(wizard, "claude_profiles", lambda: [])
    monkeypatch.setattr(plugins, "catalog", lambda: {})
    monkeypatch.setattr(wizard, "machine_setup", lambda p: 0)


def written():
    return config.load(check_paths=False)


def test_defaults_turn_compact_on_in_dry_run_for_claude(quiet_wizard, monkeypatch):
    monkeypatch.setattr(wizard, "detect_agents", lambda: ["claude"])
    assert wizard.run(assume_yes=True) == 0
    cfg = written()
    assert cfg.compact["enabled"] is True and cfg.compact["dry_run"] is True


def test_letting_compact_act_turns_dry_run_off(quiet_wizard, monkeypatch):
    monkeypatch.setattr(wizard, "detect_agents", lambda: ["claude"])
    monkeypatch.setattr(wizard.Prompter, "confirm",
                        lambda self, q, d=True: True if "act now" in q else d)
    wizard.run(assume_yes=True)
    assert written().compact["dry_run"] is False


def test_no_compact_without_claude(quiet_wizard, monkeypatch):
    monkeypatch.setattr(wizard, "detect_agents", lambda: ["codex"])
    wizard.run(assume_yes=True)
    assert written().compact["enabled"] is False


class Calls(list):
    def __call__(self, *a):
        self.append(a)


def test_setup_installs_a_missing_service(home, write_config, monkeypatch):
    write_config("version = 1\n[compact]\nenabled = true\n")
    installed = Calls()
    monkeypatch.setattr(compact, "service_supported", lambda: "launchd")
    monkeypatch.setattr(compact, "service_state", lambda: "missing")
    monkeypatch.setattr(compact, "install", installed)
    lines = wizard.compact_setup(written())
    assert installed == [()]
    assert any("compact" in line and "dry run" in line for line in lines), lines


def test_setup_leaves_an_installed_service_alone(home, write_config, monkeypatch):
    # The service may run from a released tag (`hk compact install --release`); a re-run of setup keeps it.
    write_config("version = 1\n[compact]\nenabled = true\ndry_run = false\n")
    installed = Calls()
    monkeypatch.setattr(compact, "service_supported", lambda: "launchd")
    monkeypatch.setattr(compact, "service_state", lambda: "running")
    monkeypatch.setattr(compact, "install", installed)
    lines = wizard.compact_setup(written())
    assert installed == [] and any("compact" in line and "running" in line for line in lines), lines


def test_setup_names_a_failed_install_and_goes_on(home, write_config, monkeypatch):
    write_config("version = 1\n[compact]\nenabled = true\n")
    monkeypatch.setattr(compact, "service_supported", lambda: "systemd --user")
    monkeypatch.setattr(compact, "service_state", lambda: "missing")
    monkeypatch.setattr(compact, "install", lambda: (_ for _ in ()).throw(SystemExit("systemctl failed: no bus")))
    lines = wizard.compact_setup(written())
    assert any("no bus" in line and "hk compact install" in line for line in lines), lines


def test_setup_without_a_service_manager_says_how_to_run_it(home, write_config, monkeypatch):
    write_config("version = 1\n[compact]\nenabled = true\n")
    monkeypatch.setattr(compact, "service_supported", lambda: None)
    assert any("hk compact run" in line for line in wizard.compact_setup(written()))


def test_setup_with_compact_off_says_how_to_turn_it_on(home, write_config):
    write_config("version = 1\n")
    assert any("compact" in line and "off" in line for line in wizard.compact_setup(written()))


# --- several Claude / Codex homes (profiles and pools, 0.62.0) ----------------------------------------

@pytest.fixture
def homes(home, monkeypatch):
    """A wizard that sees the real home folders (no stubbed claude_profiles), with Claude as the agent."""
    monkeypatch.setattr(plugins, "catalog", lambda: {})
    monkeypatch.setattr(wizard, "machine_setup", lambda p: 0)
    monkeypatch.setattr(wizard, "detect_agents", lambda: ["claude"])

    def make(*names):
        for n in names:
            (home / n).mkdir()
            (home / n / ("config.toml" if n.startswith(".codex") else "settings.json")).write_text("")
    return make


ONE_HOME_CONFIG = """\
# herdr-kit configuration. Docs: README.md and docs/reference/ in the herdr-kit folder (`herdr-kit doctor` shows where).
# Every field is optional. After editing run `hk up` (or ctrl+b shift+u inside Herdr).
version = 1

[defaults]
agent = "claude"            # claude, codex, gemini, opencode, cursor, copilot, amp … or "none"
agent_args = []
autostart = []          # projects whose agent starts with the session; ["*"] = all

[features]
hq = false                # coordinator workspace that delegates work to project agents
notifications = true      # desktop notifications from sessions you are not attached to
ci_status = "auto"        # GitHub Actions status per workspace (needs `gh`); true, false or "auto"
window_title = true       # terminal title: session (account): workspace
keybindings = true        # ctrl+b shift+c / shift+a / shift+u in Herdr
auto_update = true        # update herdr-kit automatically (once a day)

# Herdr add-ons from herdr-kit's catalog (`hk plugins` lists them; "recommended" = all recommended).
[plugins]
install = []

# Automatic /compact and /clear of agents whose context grew (`hk compact status`, docs/reference/compact.md).
[compact]
enabled = true
dry_run = true            # true: only log what it would do

# No [[session]] blocks: herdr-kit manages the default Herdr session (`herdr` / `hk open`).
# Example of a separate session per Claude Code profile:
# [[session]]
# name = "work"
# alias = "hw"
# env = { CLAUDE_CONFIG_DIR = "~/.claude-work" }

# Projects: one workspace each. Add them with `hk add <path>` or a block like:
# [[project]]
# name = "my-app"
# path = "~/code/my-app"
# [[project.tabs]]          # optional extra tab; the command starts when you first open it
# label = "Dev"
# lazy_command = "npm run dev"
"""


def config_text(home):
    return (home / ".config" / "herdr-kit" / "config.toml").read_text()


def answers(monkeypatch, confirms, asks=None):
    """Interactive-style answers: `confirms` {question fragment: bool}, `asks` {question fragment: text}; asked
    questions are recorded."""
    seen = []

    def confirm(self, q, d=True):
        seen.append(q)
        return next((v for k, v in confirms.items() if k in q), d)

    def ask(self, q, d=""):
        seen.append(q)
        return next((v for k, v in (asks or {}).items() if k in q), d)
    monkeypatch.setattr(wizard.Prompter, "confirm", confirm)
    monkeypatch.setattr(wizard.Prompter, "ask", ask)
    return seen


def test_wizard_with_one_claude_home_writes_no_profile_table(home, homes, monkeypatch):
    """One account: no [[profile]], no [[pool]], and the file is the one the wizard wrote before profiles existed,
    even when a lone Codex home exists and the operator is willing to answer a question about profiles."""
    homes(".claude", ".codex")
    seen = answers(monkeypatch, {"profile": True, "pool": True, "Name these": True})   # yes to anything on profiles
    assert wizard.run() == 0
    text = config_text(home)
    assert "[[profile]]" not in text and "[[pool]]" not in text
    assert not any("profile" in q.lower() for q in seen), seen
    assert text == ONE_HOME_CONFIG      # the bytes the wizard wrote before profiles existed (v0.61.0), as a literal


def test_wizard_yes_with_several_homes_writes_sessions_but_no_profile_table(home, homes):
    """--yes keeps today's result for several homes: one session per home, and nothing about profiles or pools."""
    homes(".claude", ".claude-w", ".codex", ".codex_w")
    assert wizard.run(assume_yes=True) == 0
    text = config_text(home)
    assert text.count("[[session]]") == 2 and "[[profile]]" not in text and "[[pool]]" not in text
    assert "CODEX_HOME" not in text


def test_wizard_offers_profiles_for_several_homes(home, homes, monkeypatch):
    homes(".claude", ".claude-w", ".codex", ".codex_w", ".codex_x")
    seen = answers(monkeypatch, {"Name these accounts": True, "Give each profile its own Herdr session": True},
                   {"Profile name for ~/.claude-w": "work", "Pool of profile 'work'": "work",
                    "Session name for ~/.claude-w": "claude-work", "Shell command": ""})
    assert wizard.run() == 0
    assert any("Name these accounts" in q for q in seen)
    text = config_text(home)
    assert text.count("[[profile]]") == 2 and text.count("[[pool]]") == 1 and '[[pool]]\nname = "work"\n' in text
    cfg = written()
    by = {p.name: p for p in cfg.profiles}
    assert set(by) == {"main", "work"} and by["main"].pool == "default" and by["work"].pool == "work"
    assert by["work"].env == {"CLAUDE_CONFIG_DIR": str(home / ".claude-w"), "CODEX_HOME": str(home / ".codex_w")}
    assert by["main"].env == {"CODEX_HOME": str(home / ".codex")}
    assert {s.name: s.profile for s in cfg.sessions} == {"claude-main": "main", "claude-work": "work"}
    assert cfg.session("claude-work").env["CLAUDE_CONFIG_DIR"] == str(home / ".claude-w")
    assert "~/.codex_x" not in text      # a Codex home without a Claude folder to go with is left alone
    assert [q.name for q in cfg.pools if not q.declared] == []
    got = []
    doctor.pools_checks(cfg, lambda state, what, fix="", id="", **kw: got.append(id))   # the doctor's own check
    assert "pool_undeclared" not in got, got
    assert "hq =" not in text.split("[[pool]]")[1].split("[[")[0] and "sees" not in text


def test_wizard_declining_the_profile_offer_writes_the_plain_sessions(home, homes, monkeypatch):
    homes(".claude", ".claude-w")
    seen = answers(monkeypatch, {"Name these accounts": False})
    assert wizard.run() == 0
    assert any("Name these accounts" in q for q in seen)
    assert "[[profile]]" not in config_text(home) and config_text(home).count("[[session]]") == 2


def test_wizard_asks_again_for_a_profile_name_or_pool_that_is_not_valid(home, homes, monkeypatch):
    homes(".claude", ".claude-w")
    replies = {"Profile name for ~/.claude": iter(["bad name!", "main"]), "Pool of profile 'main'": iter(["Bad Pool", "default"]),
               "Profile name for ~/.claude-w": iter(["main", "work"]), "Pool of profile 'work'": iter(["work"])}
    asked = []
    monkeypatch.setattr(wizard.Prompter, "confirm", lambda self, q, d=True: True)

    def ask(self, q, d=""):
        for k, it in replies.items():
            if q.startswith(k + " ") or q.startswith(k + ":") or q == k:
                asked.append(q)
                return next(it)
        return d
    monkeypatch.setattr(wizard.Prompter, "ask", ask)
    assert wizard.run() == 0
    assert {p.name: p.pool for p in written().profiles} == {"main": "default", "work": "work"}
    assert len(asked) == 7, asked


def test_integration_targets_follow_a_profiles_codex_home(home, write_config):
    """Each Codex home a session carries gets its own Herdr integration, as each Claude folder does; with none, the
    one target without an environment is unchanged."""
    from herdr_kit import setup
    write_config('version = 1\n[defaults]\nagent = "codex"\n')
    assert setup.integration_targets(written()) == [("codex", {})]
    write_config('version = 1\n[defaults]\nagent = "codex"\n[[profile]]\nname = "a"\nenv = { CODEX_HOME = "~/.codex" }\n'
                 '[[profile]]\nname = "w"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-w", CODEX_HOME = "~/.codex_w" }\n'
                 '[[session]]\nname = "sa"\nprofile = "a"\n[[session]]\nname = "sw"\nprofile = "w"\n')
    got = setup.integration_targets(written())
    assert got == [("codex", {"CODEX_HOME": str(home / ".codex")}), ("codex", {"CODEX_HOME": str(home / ".codex_w")})]


def test_wizard_writes_one_pool_table_per_distinct_non_default_pool(home, homes, monkeypatch):
    homes(".claude", ".claude-w", ".claude-x")
    answers(monkeypatch, {"Name these accounts": True},
            {"Pool of profile 'w'": "work", "Pool of profile 'x'": "work"})
    assert wizard.run() == 0
    text = config_text(home)
    assert text.count("[[pool]]") == 1 and text.count("[[profile]]") == 3
    assert [q.name for q in written().pools] == ["default", "work"]


def test_two_codex_homes_with_one_suffix_are_both_left_alone(home, homes, monkeypatch, capsys):
    """`.codex_w` and `.codex-w` have the suffix `w`: neither is paired (no silent pick), both are named as left alone."""
    homes(".claude", ".claude-w", ".codex_w", ".codex-w")
    seen = answers(monkeypatch, {"Name these accounts": True})
    assert wizard.run() == 0
    out = capsys.readouterr().out
    assert not any("Codex home" in q for q in seen), seen
    assert "CODEX_HOME" not in config_text(home)
    left = next(line for line in out.splitlines() if "Left alone" in line)
    assert "~/.codex_w" in left and "~/.codex-w" in left


def test_the_profile_paragraph_is_printed_only_when_it_asks(home, homes, monkeypatch, capsys):
    homes(".claude", ".claude-w")
    assert wizard.run(assume_yes=True) == 0
    assert "Profiles name these accounts" not in capsys.readouterr().out
    (home / ".config" / "herdr-kit" / "config.toml").unlink()
    answers(monkeypatch, {"Name these accounts": False})
    monkeypatch.setattr(wizard.Prompter, "__init__", lambda self, assume_yes: setattr(self, "yes", False))
    assert wizard.run() == 0
    assert "Profiles name these accounts" in capsys.readouterr().out


# --- the shell hook of another folder -----------------------------------------------------------------

RC_ABOVE, RC_BELOW = "export A=1\n\n", "alias b=true\n"


def hook(command, extra=""):
    return f'{setup.RC_BEGIN}\n{extra}eval "$("{command}" shell-init zsh)"\n{setup.RC_END}\n'


@pytest.fixture
def rc(home, write_config, monkeypatch):
    """The .zshrc of a throwaway ZDOTDIR on a machine with a config; `init` keeps it and runs the machine setup."""
    zdot = home / "zdot"
    zdot.mkdir()
    monkeypatch.setenv("ZDOTDIR", str(zdot))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    write_config('version = 1\n[defaults]\nagent = "none"\n[features]\nkeybindings = false\nnotifications = false\n'
                 'ci_status = false\n')
    path = zdot / ".zshrc"
    assert setup.rc_file() == (path, "zsh")      # never the rc file of whoever runs the tests
    return path


def rc_backups(rc):
    return sorted(rc.parent.glob(".zshrc.bak-herdr-kit-*"))


@pytest.mark.parametrize("assume_yes", [True, False], ids=["--yes", "no terminal"])
def test_a_hook_of_another_folder_is_pointed_at_this_one(home, rc, monkeypatch, capsys, assume_yes):
    monkeypatch.setattr("sys.stdin", io.StringIO(""))      # not a terminal
    other = home / "releases" / "herdr-kit-0.0.1"
    old = RC_ABOVE + hook(other / "bin" / "herdr-kit") + RC_BELOW
    rc.write_text(old)
    assert wizard.run(assume_yes=assume_yes) == 0
    assert rc.read_text() == RC_ABOVE + setup.rc_snippet("zsh") + RC_BELOW
    assert [b.read_text() for b in rc_backups(rc)] == [old]
    out = capsys.readouterr().out
    line = next(line for line in out.splitlines() if "shell hook" in line)
    assert "~/zdot/.zshrc" in line and "new terminal" in line, out
    assert setup.rc_stale() is None


@pytest.mark.parametrize("extra", ["", "export HK_EXTRA=1\n"], ids=["as written", "with a line of the user's"])
def test_a_hook_of_this_folder_is_left_alone(rc, capsys, extra):
    text = RC_ABOVE + hook(setup.ROOT / "bin" / "herdr-kit", extra) + RC_BELOW
    rc.write_text(text)
    assert setup.rc_stale() is None
    assert wizard.run(assume_yes=True) == 0
    assert rc.read_bytes() == text.encode() and rc_backups(rc) == []
    assert "shell hook in ~/zdot/.zshrc" in capsys.readouterr().out


def test_declining_leaves_the_hook_and_says_where_it_points(home, rc, monkeypatch, capsys):
    other = home / "releases" / "herdr-kit-0.0.1"
    text = RC_ABOVE + hook(other / "bin" / "herdr-kit") + RC_BELOW
    rc.write_text(text)
    asked = []

    def confirm(self, q, d=True):
        if "shell hook" not in q:
            return d
        asked.append((q, d))
        return False
    monkeypatch.setattr(wizard.Prompter, "confirm", confirm)
    assert wizard.run() == 0
    assert len(asked) == 1 and asked[0][1] is True, asked      # the default is yes
    assert "~/releases/herdr-kit-0.0.1" in asked[0][0] and "~/zdot/.zshrc" in asked[0][0], asked
    assert rc.read_bytes() == text.encode() and rc_backups(rc) == []
    out = capsys.readouterr().out
    assert any("still points at ~/releases/herdr-kit-0.0.1" in line for line in out.splitlines()), out


def test_rc_stale_names_what_the_block_names(home, rc):
    assert setup.rc_stale() is None                                      # no rc file
    rc.write_text(RC_ABOVE)
    assert setup.rc_stale() is None                                      # no block
    other = home / "elsewhere"
    rc.write_text(hook(other / "bin" / "herdr-kit"))
    assert setup.rc_stale() == str(other)
    rc.write_text(hook(home / "tools" / "hk"))                           # not a herdr-kit folder: the command
    assert setup.rc_stale() == str(home / "tools" / "hk")
    rc.write_text(f'{setup.RC_BEGIN}\neval "$(herdr-kit shell-init zsh)"\n{setup.RC_END}\n')
    assert setup.rc_stale() == "herdr-kit"
    here = setup.ROOT / "bin" / "herdr-kit"
    (home / "link").symlink_to(here)
    rc.write_text(hook(home / "link"))                                   # another way to name this folder's command
    assert setup.rc_stale() is None
    rc.write_text(hook("$HOME/link"))
    assert setup.rc_stale() is None
    rc.write_text(f'{setup.RC_BEGIN}\neval "$(~/link shell-init zsh)"\n{setup.RC_END}\n')
    assert setup.rc_stale() is None                                      # the shell expands `~` in a bare word
    rc.write_text(hook("~/link"))
    assert setup.rc_stale() == "~/link"                                  # but not in quotes: that hook finds nothing
    rc.write_text(hook(other / "bin" / "herdr-kit",f"# was: {hook(here).splitlines()[1]}\n"))
    assert setup.rc_stale() == str(other)                                # a commented-out line names nothing
    rc.write_text(f"{setup.RC_BEGIN}\n# off for now\n{setup.RC_END}\n")
    assert setup.rc_stale() is None                                      # a block that runs nothing is left as it is


# --- what counts as a block ---------------------------------------------------------------------------

# Lines of the user's own that mention or repeat the begin marker above a real block.
NOT_A_BLOCK = {
    "marker in a comment": f"# see {setup.RC_BEGIN} below\nexport KEEP=1\n",
    "stray begin line": f"{setup.RC_BEGIN}\nexport KEEP=1\n",
    "indented stray begin line": f"  {setup.RC_BEGIN} \nexport KEEP=1\n",
}


@pytest.mark.parametrize("own", NOT_A_BLOCK.values(), ids=NOT_A_BLOCK)
def test_rewriting_the_hook_keeps_the_lines_above_the_real_block(home, rc, own):
    other = home / "releases" / "herdr-kit-0.0.1"
    rc.write_text(RC_ABOVE + own + hook(other / "bin" / "herdr-kit") + RC_BELOW)
    assert setup.rc_installed() and setup.rc_stale() == str(other)
    assert setup.install_rc() == rc
    assert rc.read_text() == RC_ABOVE + own + setup.rc_snippet("zsh") + RC_BELOW
    assert setup.rc_stale() is None and setup.install_rc() is None


@pytest.mark.parametrize("own", NOT_A_BLOCK.values(), ids=NOT_A_BLOCK)
def test_removing_the_hook_keeps_the_lines_above_the_real_block(home, rc, own):
    rc.write_text("export A=1\n" + own + hook(home / "bin" / "herdr-kit") + RC_BELOW)
    assert setup.remove_rc() == [rc]
    assert rc.read_text() == "export A=1\n" + own + RC_BELOW
    assert not setup.rc_installed() and setup.remove_rc() == []


NO_BLOCK = {
    "marker in a comment": f"# see {setup.RC_BEGIN} and {setup.RC_END}\n",
    "begin line without an end line": f'{setup.RC_BEGIN}\neval "$(/old/bin/herdr-kit shell-init zsh)"\n\n\n',
    "end marker only inside a line": f"{setup.RC_BEGIN}\nexport KEEP=1 {setup.RC_END}\n\n\n",
    "end marker with text glued to it": f"{setup.RC_BEGIN}\nexport KEEP=1\n{setup.RC_END}x\n\n\n",
}


@pytest.mark.parametrize("own", NO_BLOCK.values(), ids=NO_BLOCK)
def test_without_two_whole_marker_lines_there_is_no_hook(rc, own):
    rc.write_text(own)
    assert not setup.rc_installed() and setup.rc_stale() is None
    assert setup.remove_rc() == [] and rc.read_text() == own
    assert setup.install_rc() == rc                                      # added below, nothing of the user's replaced
    assert rc.read_text() == own.rstrip("\n") + "\n\n" + setup.rc_snippet("zsh")
    assert setup.rc_installed() and setup.rc_stale() is None and setup.install_rc() is None


def test_blanks_around_a_marker_line_still_make_a_block(home, rc):
    other = home / "elsewhere"
    block = f'  {setup.RC_BEGIN}  \n  eval "$("{other}/bin/herdr-kit" shell-init zsh)"\n\t{setup.RC_END} '
    rc.write_text(RC_ABOVE + block)                                      # and no newline at the end of the file
    assert setup.rc_installed() and setup.rc_stale() == str(other)
    assert setup.install_rc() == rc
    assert rc.read_text() == RC_ABOVE + block.replace(f"{other}/bin/herdr-kit", str(setup.ROOT / "bin" / "herdr-kit"))
    rc.write_text("export A=1\n" + block)
    assert setup.remove_rc() == [rc] and rc.read_text() == "export A=1\n"


def test_with_two_blocks_both_are_rewritten_and_both_are_removed(home, rc):
    """Each block is handled on its own: the rewrite leaves two equal blocks, the line between them stays."""
    one, two = hook(home / "one" / "bin" / "herdr-kit"), hook(home / "two" / "bin" / "herdr-kit")
    rc.write_text(RC_ABOVE + one + "export BETWEEN=1\n" + two + RC_BELOW)
    assert setup.rc_stale() == str(home / "two")
    assert setup.install_rc() == rc
    new = setup.rc_snippet("zsh")
    assert rc.read_text() == RC_ABOVE + new + "export BETWEEN=1\n" + new + RC_BELOW
    assert setup.remove_rc() == [rc]
    assert rc.read_text() == "export A=1\nexport BETWEEN=1\n" + RC_BELOW


@pytest.mark.parametrize("name", [r"a\d", r"a\1", r"a\n", r"a\\b", r"a\g<0>"])
def test_a_folder_with_a_backslash_is_written_as_it_is(home, rc, monkeypatch, name):
    rc.write_text(RC_ABOVE + hook(home / "old" / "bin" / "herdr-kit") + RC_BELOW)
    monkeypatch.setattr(setup, "ROOT", home / name)
    assert setup.install_rc() == rc
    assert rc.read_text() == RC_ABOVE + setup.rc_snippet("zsh") + RC_BELOW
    assert setup.rc_stale() is None and setup.install_rc() is None


@pytest.mark.parametrize("with_block", [False, True], ids=["adding", "repointing"])
def test_a_rc_file_that_cannot_be_written_is_a_warning_and_init_goes_on(home, rc, monkeypatch, capsys, with_block):
    text = RC_ABOVE + (hook(home / "old" / "bin" / "herdr-kit") if with_block else "")
    rc.write_text(text)

    def refuse(*a, **kw):
        raise PermissionError(13, "Permission denied", str(rc))
    monkeypatch.setattr(setup, "install_rc", refuse)
    assert wizard.run(assume_yes=True) == 0
    out = capsys.readouterr().out
    line = next(line for line in out.splitlines() if "could not write" in line)
    assert "!" in line and "~/zdot/.zshrc" in line and "Permission denied" in line, out
    assert "added to" not in out and "now points at" not in out, out
    after = out[out.index(line):]
    assert "compact: off" in after and "Next steps" in after, out           # the later steps ran
    assert rc.read_text() == text
