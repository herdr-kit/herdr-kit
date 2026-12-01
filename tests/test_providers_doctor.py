# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Providers a start may use, the doctor rows and `hk profile show` (v0.65.0): an explicit `[[profile]] providers` list
refuses (and `hk up` skips) a project of a kind it leaves out, an absent list refuses nothing; `doctor.provider_checks`
(all WARN, none on a Claude-only config) and the providers lines of `hk profile show`. No test runs `codex` or `gemini`:
the CLI is a stub on a hermetic PATH and `providers.cli_version` is monkeypatched. No test prints an env value."""
import json
import sys

import pytest

from herdr_kit import cli, compact, doctor, providers, reconcile

SECRET = "sk-secret-value"
TOKEN_SECRET = "second-value-never-printed"
NEW_ROWS = ("provider_missing_home", "provider_cli_missing", "provider_shared_home", "profile_env_credential",
            "model_unmapped")


@pytest.fixture
def env(home, write_config, fake_herdr, monkeypatch):
    """Hermetic doctor and start: a PATH holding python3 and a `claude` stub (`tools(...)` adds more), Herdr 0.9.3 linked,
    `providers.cli_version` answering from `env.versions`, no server started."""
    bindir = home / "bin"
    bindir.mkdir()
    (bindir / "python3").symlink_to(sys.executable)
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    monkeypatch.setattr(doctor.herdr, "version", lambda: (0, 9, 3))
    monkeypatch.setattr(doctor.setup, "plugin_status", lambda: "linked")
    monkeypatch.setattr(compact, "service_state", lambda: "missing")
    monkeypatch.setattr(compact, "watchdog_problem", lambda cfg: None)
    monkeypatch.setattr(reconcile, "ensure_server", lambda s, dry=False: True)

    class Env:
        def __init__(self):
            self.home, self.fake, self.versions = home, fake_herdr, {}
            monkeypatch.setattr(providers, "cli_version", lambda kind: self.versions.get(kind))
            self.tools("claude")

        def tools(self, *names):
            for n in names:
                (bindir / n).write_text("#!/bin/sh\nexit 0\n")
                (bindir / n).chmod(0o755)

        def config(self, text, **fields):
            for d in ("api", "cx", "gx"):
                (home / d).mkdir(exist_ok=True)
            write_config('[defaults]\nagent = "none"\n[features]\nwindow_title = false\n'
                         + text.format(home=home, **fields))

        def sessions(self, *names):
            self.fake.set({"sessions": {n: {"running": True, "workspaces": [], "agents": []} for n in names}})
            (home / "herdr-calls.log").write_text("")

        def calls(self):
            return [json.loads(x) for x in (home / "herdr-calls.log").read_text().splitlines()]

        def started(self):
            return [c["args"] for c in self.calls() if c["args"][:2] == ["agent", "start"]]

        def report(self, capsys):
            code = doctor.run(as_json=True)
            out = capsys.readouterr().out
            report = json.loads(out)
            assert report["exit_code"] == code
            return report, {c["id"]: c for c in report["checks"]}, out
    return Env()


def as_agent(monkeypatch, session):
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", session)


def run_hk(capsys, *argv):
    capsys.readouterr()
    try:
        code = cli.main(list(argv))
        code = 0 if code is None else code
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        if isinstance(e.code, str):
            print(e.code, file=sys.stderr)
    cap = capsys.readouterr()
    return code, cap.out, cap.err


# One profile, one session, a Codex project `cx`; `{prof}` is open to the profile's own lines.
ONE = '''
[[profile]]
name = "p"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-p"{penv} }}
{prof}
[[session]]
name = "s1"
profile = "p"
{sess}
[[project]]
name = "cx"
path = "{home}/cx"
agent = "codex"
{proj}
[[project]]
name = "api"
path = "{home}/api"
agent = "claude"
'''


def one(env, prof="", penv="", sess="", proj=""):
    env.config(ONE, prof=prof, penv=penv, sess=sess, proj=proj)


# --- start, up ------------------------------------------------------------------------------------------------------

def test_an_absent_providers_list_never_refuses_a_start(env, capsys):
    one(env)                                              # no `providers`, no CODEX_HOME anywhere
    env.sessions("s1")
    code, out, err = run_hk(capsys, "start", "cx")
    assert code == 0 and "lists providers" not in out + err
    (args,) = env.started()
    assert args[args.index("--kind") + 1] == "codex"


def test_an_explicit_list_without_the_kind_refuses_start_and_up_with_the_config_line(env, capsys):
    one(env, prof='providers = ["claude"]')
    env.sessions("s1")
    line = 'profile p lists providers [claude]; add "codex" to its providers in [[profile]] p'
    code, out, err = run_hk(capsys, "start", "cx")
    assert code == 1 and f"hk start: s1/cx: {line}" in err
    assert env.started() == [] and [c for c in env.calls() if c["args"][1] in ("create", "start", "rename", "split")] == []
    code, out, err = run_hk(capsys, "up", "--start", "cx")     # `hk up` goes on with the rest and says why cx is not started
    assert f"[s1] ! cx/cx: {line}" in out + err
    assert [a for a in env.started() if "codex" in a] == []
    one(env, prof='providers = ["claude", "codex"]')      # the positive control: add the kind, it starts
    code, out, err = run_hk(capsys, "start", "cx")
    assert code == 0 and [a[a.index("--kind") + 1] for a in env.started()] == ["codex"]


def test_an_explicit_list_that_has_the_kind_refuses_nothing_of_a_claude_project(env, capsys):
    one(env, prof='providers = ["claude"]')
    env.sessions("s1")
    code, out, err = run_hk(capsys, "start", "api")       # the control: the refusal is of the kind, not of the list
    assert code == 0 and [a[a.index("--kind") + 1] for a in env.started()] == ["claude"]


# --- the rows -------------------------------------------------------------------------------------------------------

def test_missing_home_row_names_session_and_project(env, capsys):
    one(env, prof='providers = ["claude"]')
    report, by, _ = env.report(capsys)
    row = by["provider_missing_home:s1/cx"]
    assert row["state"] == "warn" and "s1/cx" in row["what"] and "profile p" in row["what"]
    assert row["fix"] == 'add "codex" to its providers in [[profile]] p'
    assert not any(i.startswith("provider_missing_home") and i != "provider_missing_home:s1/cx" for i in by)
    one(env, prof='providers = ["claude", "codex"]')      # the controls: the kind is listed ...
    assert not any(i.startswith("provider_missing_home") for i in env.report(capsys)[1])
    one(env)                                              # ... or there is no list at all
    assert not any(i.startswith("provider_missing_home") for i in env.report(capsys)[1])


def test_the_credential_row_names_the_key_and_never_the_value(env, capsys, home):
    env.tools("codex")
    one(env, penv=f', CODEX_HOME = "{home}/.codex_p", OPENAI_API_KEY = "{SECRET}", FOO_KEY = "{SECRET}", '
                  f'apikey_x = "{SECRET}", KEYBOARD = "{SECRET}"', sess=f'env = {{ GH_TOKEN = "{TOKEN_SECRET}" }}')
    report, by, raw = env.report(capsys)
    rows = {i: c for i, c in by.items() if i.startswith("profile_env_credential")}
    assert sorted(rows) == ["profile_env_credential:profile.p:FOO_KEY", "profile_env_credential:profile.p:OPENAI_API_KEY",
                            "profile_env_credential:profile.p:apikey_x", "profile_env_credential:session.s1:GH_TOKEN"]
    assert all(r["state"] == "warn" for r in rows.values())
    assert "OPENAI_API_KEY" in rows["profile_env_credential:profile.p:OPENAI_API_KEY"]["what"]
    fix = rows["profile_env_credential:profile.p:FOO_KEY"]["fix"]
    assert "login command" in fix and "not the config" in fix
    assert not any("CODEX_HOME" in i or "KEYBOARD" in i or "CLAUDE_CONFIG_DIR" in i for i in rows)    # the home variables, a plain word
    assert SECRET not in raw and TOKEN_SECRET not in raw                                 # the JSON
    assert doctor.run() in (0, 1)
    text = capsys.readouterr().out
    assert "OPENAI_API_KEY" in text and SECRET not in text and TOKEN_SECRET not in text   # the text
    code, show, _ = run_hk(capsys, "profile", "show", "p", "--json")
    assert code == 0 and "OPENAI_API_KEY" in json.loads(show)["env_keys"] and SECRET not in show
    code, show, _ = run_hk(capsys, "profile", "show", "p")
    assert "OPENAI_API_KEY" in show and SECRET not in show and TOKEN_SECRET not in show


TWO_POOLS = '''
[[pool]]
name = "work"
[[pool]]
name = "private"
[[profile]]
name = "wa"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-wa", CODEX_HOME = "{wa}" }}
[[profile]]
name = "pa"
pool = "private"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-pa", CODEX_HOME = "{pa}", PRIV_TOKEN = "{secret}" }}
{more}
[[session]]
name = "swa"
profile = "wa"
[[session]]
name = "spa"
profile = "pa"
'''


def two_pools(env, home, wa="cx_a", pa="cx_b", more=""):
    env.tools("codex")
    env.config(TWO_POOLS, wa=home / wa, pa=home / pa, secret=SECRET, more=more)


def shared(by):
    return {i for i in by if i.startswith("provider_shared_home")}


def test_shared_home_row_for_two_pools_resolving_to_one_codex_home(env, capsys, home):
    (home / "cx_a").mkdir()
    (home / "cx_b").symlink_to(home / "cx_a")                         # a symlink: two spellings, one real path
    two_pools(env, home)
    _, by, _ = env.report(capsys)
    assert shared(by) == {"provider_shared_home:wa:pa:codex"}
    row = by["provider_shared_home:wa:pa:codex"]
    assert row["state"] == "warn" and str((home / "cx_a").resolve()) in row["what"] and "CODEX_HOME" in row["fix"]
    two_pools(env, home, pa="cx_a")                                   # the same path spelled twice
    assert shared(env.report(capsys)[1]) == {"provider_shared_home:wa:pa:codex"}


def test_shared_home_controls_two_homes_of_two_pools_and_two_profiles_of_one_pool(env, capsys, home):
    (home / "cx_a").mkdir()
    (home / "cx_b").mkdir()
    two_pools(env, home)                                              # two real folders: nothing shared
    assert shared(env.report(capsys)[1]) == set()
    two_pools(env, home, pa="cx_a", more='[[profile]]\nname = "pb"\npool = "private"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-pb" }\n')
    assert shared(env.report(capsys)[1]) == {"provider_shared_home:wa:pa:codex"}
    env.config('[[profile]]\nname = "a"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-a1", CODEX_HOME = "{home}/cx_a" }}\n'
               '[[profile]]\nname = "b"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-b1", CODEX_HOME = "{home}/cx_a" }}\n'
               '[[session]]\nname = "sa"\nprofile = "a"\n[[session]]\nname = "sb"\nprofile = "b"\n')
    assert shared(env.report(capsys)[1]) == set()                     # one pool: the wall is not crossed


def test_shared_home_row_for_a_shared_config_toml_skills_or_memories(env, capsys, home):
    for d in ("cx_a", "cx_b"):
        (home / d).mkdir()
    (home / "cx_a" / "config.toml").write_text("model = 'x'\n")        # its content is never read
    (home / "cx_a" / "skills").mkdir()
    two_pools(env, home)
    assert shared(env.report(capsys)[1]) == set()                     # same names, different files: nothing shared
    (home / "cx_b" / "config.toml").symlink_to(home / "cx_a" / "config.toml")
    _, by, _ = env.report(capsys)
    assert shared(by) == {"provider_shared_home:wa:pa:codex"} and "config.toml" in by["provider_shared_home:wa:pa:codex"]["what"]
    (home / "cx_b" / "config.toml").unlink()
    (home / "cx_b" / "skills").symlink_to(home / "cx_a" / "skills")
    assert shared(env.report(capsys)[1]) == {"provider_shared_home:wa:pa:codex"}


def test_cli_missing_row(env, capsys, home):
    env.config('[[profile]]\nname = "p"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-p", CODEX_HOME = "{home}/.codex_p" }}\n'
               '[[session]]\nname = "s1"\nprofile = "p"\n')
    _, by, _ = env.report(capsys)
    row = by["provider_cli_missing:codex"]
    assert row["state"] == "warn" and "codex" in row["what"] and "profile p" in row["what"] and row["fix"] == "install codex"
    env.tools("codex")                                                # the control: it is on PATH
    assert "provider_cli_missing:codex" not in env.report(capsys)[1]


def test_cli_missing_row_leaves_a_kind_a_project_runs_to_its_agent_row(env, capsys, home):
    one(env, penv=f', CODEX_HOME = "{home}/.codex_p"')
    _, by, _ = env.report(capsys)
    assert "provider_cli_missing:codex" not in by and by["agent:codex"]["state"] == "warn"


CONFIGURED = '[[session]]\nname = "s1"\nenv = {{ CODEX_HOME = "{home}/.codex_x" }}\n'      # a provider is configured
UNCONFIGURED = '[[session]]\nname = "s1"\n'
PROJECTS = '''
[[project]]
name = "cx"
path = "{home}/cx"
agent = "codex"
model = "gpt-x"
effort = "high"
[[project]]
name = "gx"
path = "{home}/gx"
agent = "gemini"
agents = ["One", "Two"]
models = {{ Two = {{ effort = "low" }} }}
[[project]]
name = "api"
path = "{home}/api"
agent = "claude"
effort = "high"
'''


def unmapped(env, capsys):
    return {i for i in env.report(capsys)[1] if i.startswith("model_unmapped")}


def test_model_unmapped_row_for_effort_on_codex_and_gemini(env, capsys):
    env.config(CONFIGURED + PROJECTS)
    _, by, _ = env.report(capsys)
    rows = {i for i in by if i.startswith("model_unmapped")}
    assert rows == {"model_unmapped:cx/cx", "model_unmapped:gx/two"}
    assert by["model_unmapped:cx/cx"]["state"] == "warn" and "'high'" in by["model_unmapped:cx/cx"]["what"]
    env.config(CONFIGURED + '[[project]]\nname = "cx"\npath = "{home}/cx"\nagent = "codex"\nmodel = "gpt-x"\n')
    assert not any(i.startswith("model_unmapped") for i in env.report(capsys)[1])     # the control: a model alone is mapped


def test_model_unmapped_is_silent_without_a_configured_provider(env, capsys):
    """V4: the default path prints what 0.64.1 printed; the same config with a provider configured warns."""
    env.config(UNCONFIGURED + PROJECTS)
    assert unmapped(env, capsys) == set()
    env.config(CONFIGURED + PROJECTS)
    assert unmapped(env, capsys) == {"model_unmapped:cx/cx", "model_unmapped:gx/two"}      # the control


def test_a_claude_model_name_on_another_kind_is_a_warn_row_only_when_configured(env, capsys):
    cfg = ('[[project]]\nname = "cx"\npath = "{home}/cx"\nagent = "codex"\nmodel = "sonnet"\n'
           '[[project]]\nname = "gx"\npath = "{home}/gx"\nagent = "gemini"\nmodel = "gemini-3"\n')
    env.config(UNCONFIGURED + cfg)
    assert unmapped(env, capsys) == set()
    env.config(CONFIGURED + cfg)
    _, by, raw = env.report(capsys)
    assert {i for i in by if i.startswith("model_unmapped")} == {"model_unmapped:cx/cx:model"}   # gemini-3 is gemini's own
    row = by["model_unmapped:cx/cx:model"]
    assert row["state"] == "warn" and "cx/cx" in row["what"] and "'sonnet' is a Claude model name, not passed to codex" in row["what"]


def test_no_provider_row_on_a_claude_only_config(env, capsys, home):
    env.config('[[profile]]\nname = "p"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-p", ANTHROPIC_API_KEY = "' + SECRET + '" }}\n'
               '[[session]]\nname = "s1"\nprofile = "p"\nenv = {{ MY_TOKEN = "' + SECRET + '" }}\n'
               '[[project]]\nname = "api"\npath = "{home}/api"\nagent = "claude"\neffort = "high"\n')
    _, by, raw = env.report(capsys)
    assert not [i for i in by if i.split(":")[0] in NEW_ROWS] and SECRET not in raw
    one(env, penv=f', CODEX_HOME = "{home}/.codex_p", MY_API_KEY = "{SECRET}"')     # the control: a configured Codex shows them
    assert any(i.startswith("profile_env_credential") for i in env.report(capsys)[1])


def test_the_doctor_exit_code_is_unchanged_by_the_new_rows(env, capsys, home):
    quiet = '[[profile]]\nname = "p"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-p" }}\n[[session]]\nname = "s1"\nprofile = "p"\n'
    env.config(quiet)
    base, _, _ = env.report(capsys)
    env.tools("codex")
    env.config('[[profile]]\nname = "p"\nproviders = ["codex"]\nenv = {{ CODEX_HOME = "{home}/.codex_p", ZZ_TOKEN = "x" }}\n'
               '[[session]]\nname = "s1"\nprofile = "p"\n[[project]]\nname = "cx"\npath = "{home}/cx"\nagent = "codex"\neffort = "low"\n'
               '[[project]]\nname = "api"\npath = "{home}/api"\nagent = "claude"\n')
    seen, by, _ = env.report(capsys)
    new = [c for c in seen["checks"] if c["id"].split(":")[0] in NEW_ROWS]
    assert {c["id"] for c in new} == {"profile_env_credential:profile.p:ZZ_TOKEN", "model_unmapped:cx/cx",
                                      "provider_missing_home:s1/api"}
    assert all(c["state"] == "warn" for c in new)
    assert (seen["exit_code"], seen["problems"], seen["level"]["id"]) == (base["exit_code"], base["problems"], base["level"]["id"])


def test_the_rows_are_hidden_from_an_agent_of_another_pool_and_counted(env, capsys, home, monkeypatch):
    (home / "cx_a").mkdir()
    (home / "cx_b").symlink_to(home / "cx_a")
    two_pools(env, home)
    plain, by, _ = env.report(capsys)
    assert "profile_env_credential:profile.pa:PRIV_TOKEN" in by and shared(by)
    as_agent(monkeypatch, "swa")
    code, out, _ = run_hk(capsys, "doctor", "--json")
    seen = json.loads(out)
    ids = {c["id"] for c in seen["checks"]}
    assert "profile_env_credential:profile.pa:PRIV_TOKEN" not in ids and not shared(dict.fromkeys(ids))     # the other pool's row; the row naming both
    mine = " ".join(c["what"] for c in seen["checks"] if c["id"].startswith(("profile_env", "provider_")))
    assert "PRIV_TOKEN" not in out and SECRET not in out and "spa" not in mine
    assert seen["hidden"] == len(plain["checks"]) - len(seen["checks"]) >= 2
    assert (seen["problems"], seen["warnings"], seen["exit_code"]) == (plain["problems"], plain["warnings"], plain["exit_code"])
    as_agent(monkeypatch, "spa")                                      # the control: its own pool's row is shown
    seen = json.loads(run_hk(capsys, "doctor", "--json")[1])
    assert "profile_env_credential:profile.pa:PRIV_TOKEN" in {c["id"] for c in seen["checks"]}


# --- hk profile show, hk profile list --------------------------------------------------------------------------------

SHOW = '''
[[profile]]
name = "w"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-w", CODEX_HOME = "{home}/.codex_w", GEMINI_CLI_HOME = "{home}/gem_w", OPENAI_API_KEY = "''' + SECRET + '''" }}
[[session]]
name = "s1"
profile = "w"
[[profile]]
name = "plain"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-plain" }}
[[session]]
name = "s2"
profile = "plain"
[[profile]]
name = "cxonly"
providers = ["codex"]
env = {{ CODEX_HOME = "{home}/.codex_only" }}
[[session]]
name = "s3"
profile = "cxonly"
'''

CAPS_OFF = "statefile (not implemented for {k}); context (not implemented for {k}); usage (not implemented for {k}); " \
           "model (not implemented for {k}); compact (not implemented for {k}); resume (not implemented for {k})"


def test_profile_show_lists_providers_with_tier_and_off_reasons(env, capsys, home):
    env.config(SHOW)
    env.versions.update({"claude": "2.1.300 (Claude Code)", "codex": "codex-cli 0.1.0"})       # gemini: not found
    code, out, _ = run_hk(capsys, "profile", "show", "w")
    h = str(home)
    assert code == 0 and out == (
        "profile    w\npool       default\n" f"config dir {h}/.claude-w\nsessions   s1\n"
        "env keys   CLAUDE_CONFIG_DIR, CODEX_HOME, GEMINI_CLI_HOME, OPENAI_API_KEY\n"
        f"provider   claude  home {h}/.claude-w  cli 2.1.300 (Claude Code)  tier 3  "
        "caps run,statefile,context,usage,model,compact,resume\n"
        f"provider   codex  home {h}/.codex_w  cli codex-cli 0.1.0  tier 1  caps run  off: " + CAPS_OFF.format(k="codex") + "\n"
        f"provider   gemini  home {h}/gem_w/.gemini  cli not found  tier 1  caps run  off: " + CAPS_OFF.format(k="gemini") + "\n")
    assert SECRET not in out
    code, out, _ = run_hk(capsys, "profile", "show", "w", "--json")
    row = json.loads(out)
    assert SECRET not in out and row["env_keys"] == ["CLAUDE_CONFIG_DIR", "CODEX_HOME", "GEMINI_CLI_HOME", "OPENAI_API_KEY"]
    assert row["providers"] == [
        {"kind": "claude", "home": f"{h}/.claude-w", "cli": "2.1.300 (Claude Code)", "tier": 3,
         "caps": ["run", "statefile", "context", "usage", "model", "compact", "resume"], "off": {}},
        {"kind": "codex", "home": f"{h}/.codex_w", "cli": "codex-cli 0.1.0", "tier": 1, "caps": ["run"],
         "off": {c: "not implemented for codex" for c in ("statefile", "context", "usage", "model", "compact", "resume")}},
        {"kind": "gemini", "home": f"{h}/gem_w/.gemini", "cli": None, "tier": 1, "caps": ["run"],
         "off": {c: "not implemented for gemini" for c in ("statefile", "context", "usage", "model", "compact", "resume")}}]


def test_profile_show_of_a_claude_profile_is_unchanged(env, capsys, home):
    env.config(SHOW)
    env.versions["claude"] = "2.1.300 (Claude Code)"
    code, out, _ = run_hk(capsys, "profile", "show", "plain")
    assert code == 0 and out == ("profile    plain\npool       default\n" f"config dir {home}/.claude-plain\nsessions   s2\n"
                                 "env keys   CLAUDE_CONFIG_DIR\n")
    code, out, _ = run_hk(capsys, "profile", "show", "plain", "--json")
    assert sorted(json.loads(out)) == ["config_dir", "env_keys", "implicit", "name", "pool", "sessions"]


def test_profile_list_shows_no_config_dir_for_a_profile_without_claude(env, capsys, home):
    env.config(SHOW)
    code, out, _ = run_hk(capsys, "profile", "list", "--json")
    rows = {r["name"]: r for r in json.loads(out)}
    assert rows["cxonly"]["config_dir"] == "-" and rows["plain"]["config_dir"] == f"{home}/.claude-plain"
    code, out, _ = run_hk(capsys, "profile", "list")
    assert any(ln.split()[:3] == ["cxonly", "default", "-"] for ln in out.splitlines())
    code, out, _ = run_hk(capsys, "profile", "show", "cxonly")
    assert "config dir -\n" in out and "provider   codex  " in out and "provider   claude" not in out
