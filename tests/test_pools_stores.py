# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The pool wall over HQ's stores and the last read-only views: `hk process` and `hk improve` keep their records in the
caller's pool (an agent of a pool other than `default` uses `pools/<pool>/hq`, a human and a default-pool agent the HQ
folder as before; an agent whose pool is unknown is refused), `hk quality report` and `hk rules status` show an agent its
pools only, `hk pool adopt` and the config-writing commands refuse an agent for another pool's profile, `hk switch --pool`
refuses a pane of no known pool, and one pool changes nothing."""
import json

import pytest

from herdr_kit import cli, config, doctor, switch

MULTI = '''
[[profile]]
name = "pd"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_d" }}
[[profile]]
name = "pw"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_w" }}
[[profile]]
name = "pp"
pool = "private"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_p" }}
[[pool]]
name = "work"
[[pool]]
name = "private"
[[session]]
name = "sd"
profile = "pd"
projects = ["dapp"]
[[session]]
name = "sw"
profile = "pw"
projects = ["wapp"]
[[session]]
name = "sp"
profile = "pp"
projects = ["papp"]
[[project]]
name = "dapp"
path = "{home}/dapp"
agents = ["Dee"]
[[project]]
name = "wapp"
path = "{home}/wapp"
agents = ["Wanda"]
[[project]]
name = "papp"
path = "{home}/papp"
agents = ["Pia"]
'''

SINGLE = '''
[[session]]
name = "sa"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_a" }}
projects = ["app"]
[[project]]
name = "app"
path = "{home}/app"
agents = ["Dev"]
'''


def load(home, write_config, text):
    for d in ("dapp", "wapp", "papp", "app"):
        (home / d).mkdir(exist_ok=True)
    write_config(text.format(home=home))
    return config.load()


@pytest.fixture
def multi(home, write_config):
    return load(home, write_config, MULTI)


@pytest.fixture
def single(home, write_config):
    return load(home, write_config, SINGLE)


def as_agent(monkeypatch, session):
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", session)


def as_human(monkeypatch):
    monkeypatch.delenv("HERDR_ENV", raising=False)
    monkeypatch.delenv("HERDR_SESSION", raising=False)


def run(argv, capsys):
    code = 0
    try:
        cli.main(argv)
    except SystemExit as e:
        code = e.code
    out = capsys.readouterr()
    return code, out.out, out.err


def new_process(home, name, monkeypatch, capsys):
    brief = home / f"{name}.md"
    brief.write_text(f"brief of {name} unique-{name}\n")
    return run(["process", "add", name, "--when", f"when {name}", "--route", "agent", "--file", str(brief)], capsys)


# --- hk process and hk improve ------------------------------------------------------------------------------------

def test_process_of_an_agent_lives_in_its_pool_only(multi, home, monkeypatch, capsys):
    as_human(monkeypatch)
    assert new_process(home, "plain-human", monkeypatch, capsys)[0] == 0              # the default store, as before
    assert (multi.hq_dir / "processes" / "plain-human.md").exists()
    as_agent(monkeypatch, "sw")
    code, out, _ = new_process(home, "work-one", monkeypatch, capsys)
    assert code == 0
    work = config.pool_hq_dir("work") / "processes"
    assert (work / "work-one.md").exists() and not (multi.hq_dir / "processes" / "work-one.md").exists()
    code, out, _ = run(["process", "list"], capsys)
    assert "work-one" in out and "plain-human" not in out
    assert "work-one" in run(["process", "find", "unique-work-one"], capsys)[1]
    assert run(["process", "show", "plain-human"], capsys)[0] != 0                   # the default store is not reachable
    as_agent(monkeypatch, "sp")
    out = run(["process", "list"], capsys)[1]
    assert "work-one" not in out and "plain-human" not in out and "no processes yet" in out
    assert run(["process", "find", "unique-work-one"], capsys)[1].startswith("no process matches")
    assert run(["process", "show", "work-one"], capsys)[0] != 0
    assert new_process(home, "private-one", monkeypatch, capsys)[0] == 0
    assert (config.pool_hq_dir("private") / "processes" / "private-one.md").exists()


def test_default_pool_agent_and_a_human_keep_todays_store(multi, home, monkeypatch, capsys):
    as_agent(monkeypatch, "sd")
    assert new_process(home, "dflt", monkeypatch, capsys)[0] == 0
    assert (multi.hq_dir / "processes" / "dflt.md").exists()
    as_human(monkeypatch)
    assert "dflt" in run(["process", "list"], capsys)[1]
    assert not (home / ".local/share/herdr-kit/pools/default").exists()
    as_agent(monkeypatch, "sw")
    assert "dflt" not in run(["process", "list"], capsys)[1]


def test_improve_of_an_agent_lives_in_its_pool_only(multi, home, monkeypatch, capsys):
    as_human(monkeypatch)
    assert run(["improve", "add", "human thing", "--why", "w"], capsys)[0] == 0
    assert (multi.hq_dir / "improvements.jsonl").exists()
    as_agent(monkeypatch, "sw")
    assert run(["improve", "add", "work thing", "--why", "w"], capsys)[0] == 0
    assert (config.pool_hq_dir("work") / "improvements.jsonl").exists()
    out = run(["improve", "list"], capsys)[1]
    assert "work thing" in out and "human thing" not in out
    as_agent(monkeypatch, "sp")
    out = run(["improve", "list"], capsys)[1]
    assert "thing" not in out and "0 open" in out
    assert run(["improve", "list", "--json"], capsys)[1].strip() == "[]"
    as_human(monkeypatch)
    out = run(["improve", "list"], capsys)[1]
    assert "human thing" in out and "work thing" not in out                              # unchanged: the default store


def test_an_agent_of_no_known_pool_is_refused_on_a_multi_pool_config(multi, home, monkeypatch, capsys):
    as_agent(monkeypatch, "ghost")
    for argv in (["process", "list"], ["process", "find", "x"], ["improve", "list"], ["improve", "add", "t", "--why", "w"]):
        code, out, err = run(argv, capsys)
        assert code == 3 and out == "" and "unknown pool for ghost" in err and argv[0] in err
    assert not (multi.hq_dir / "improvements.jsonl").exists()


def test_process_and_improve_on_a_single_pool_install_are_unchanged(single, home, monkeypatch, capsys):
    for i, env in enumerate(({}, {"HERDR_ENV": "1", "HERDR_SESSION": "sa"}, {"HERDR_ENV": "1", "HERDR_SESSION": "ghost"})):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        assert run(["improve", "add", f"thing {i}", "--why", "w"], capsys)[0] == 0
        assert new_process(home, f"p{i}", monkeypatch, capsys)[0] == 0
        for k in env:
            monkeypatch.delenv(k)
    assert len((single.hq_dir / "improvements.jsonl").read_text().splitlines()) == 3
    assert sorted(p.name for p in (single.hq_dir / "processes").iterdir()) == ["p0.md", "p1.md", "p2.md"]
    assert not (home / ".local/share/herdr-kit/pools").exists()
    assert run(["process", "list"], capsys)[1] == (
        "p0 (used 0): when p0 -> agent\np1 (used 0): when p1 -> agent\np2 (used 0): when p2 -> agent\n")


# --- hk quality report and hk rules status ------------------------------------------------------------------------

def test_quality_report_shows_an_agent_its_pool_only(multi, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["quality", "report"], capsys)
    assert code == 0 and "wapp" in out and "papp" not in out and "dapp" not in out
    assert out.splitlines()[-1] == "2 projects of another pool hidden"
    code, out, _ = run(["quality", "report", "--json"], capsys)
    j = json.loads(out)
    assert list(j["no_repo"]) == ["wapp"] and j["hidden"] == {"projects": 2}
    as_human(monkeypatch)
    out = run(["quality", "report"], capsys)[1]
    assert "wapp" in out and "papp" in out and "dapp" in out and "hidden" not in out


def test_quality_report_on_a_single_pool_install_is_unchanged(single, monkeypatch, capsys):
    for env in ({}, {"HERDR_ENV": "1", "HERDR_SESSION": "ghost"}):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        code, out, _ = run(["quality", "report"], capsys)
        lines = out.splitlines()
        assert code == 0 and len(lines) == 2 and lines[1].startswith("app  no GitHub repository  vetoes 0")
        assert "hidden" not in out and "hidden" not in run(["quality", "report", "--json"], capsys)[1]
        for k in env:
            monkeypatch.delenv(k)


def rules_rows(monkeypatch, cfg):
    """`hk rules status` for two repositories: `wrepo` (run by work's project) and `prepo` (private's)."""
    from types import SimpleNamespace

    from herdr_kit.rules import refresh
    from herdr_kit.rules import config as rules_config
    rows = [{"repo": "wrepo", "path": "/w", "current": None, "base": None, "built_at": None, "overlays": [],
             "skipped": [], "notes": [], "error": None, "text_from": "merged", "guards_from": "merged",
             "sessions_on_old": []},
            {"repo": "prepo", "path": "/p", "current": None, "base": None, "built_at": None, "overlays": [],
             "skipped": [], "notes": [], "error": None, "text_from": "merged", "guards_from": "merged",
             "sessions_on_old": []}]
    monkeypatch.setattr(refresh, "status", lambda c: list(rows))
    where = {str(config.expand("~/wapp")): "wrepo", str(config.expand("~/papp")): "prepo"}
    monkeypatch.setattr(rules_config, "repo_for",
                        lambda c, path: SimpleNamespace(name=where[str(path)]) if str(path) in where else None)


def test_rules_status_shows_an_agent_its_pools_repositories_only(multi, monkeypatch, capsys):
    rules_rows(monkeypatch, multi)
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["rules", "status"], capsys)
    assert "wrepo" in out and "prepo" not in out and out.splitlines()[-1] == "1 rules repo of another pool hidden"
    j = json.loads(run(["rules", "status", "--json"], capsys)[1])          # rows were left out: counted, as in quality
    assert [r["repo"] for r in j["repos"]] == ["wrepo"] and j["hidden"] == 1
    as_human(monkeypatch)
    out = run(["rules", "status"], capsys)[1]
    assert "wrepo" in out and "prepo" in out and "hidden" not in out


def test_rules_status_on_a_single_pool_install_is_unchanged(single, monkeypatch, capsys):
    from herdr_kit.rules import refresh
    monkeypatch.setattr(refresh, "status", lambda c: [])
    assert run(["rules", "status"], capsys)[1] == "no [[rules.repo]] in config.toml\n"
    as_agent(monkeypatch, "ghost")
    assert run(["rules", "status"], capsys)[1] == "no [[rules.repo]] in config.toml\n"


# --- hk pool adopt, hk profile, hk pool list ----------------------------------------------------------------------

def test_an_agent_may_not_adopt_another_pools_profile(multi, monkeypatch, capsys):
    as_agent(monkeypatch, "sp")
    code, out, err = run(["pool", "adopt", "pw", "--apply"], capsys)
    assert code == 3 and out == "" and "pool private" in err and "work" not in err and "profile.pool" in err
    as_agent(monkeypatch, "ghost")
    assert run(["pool", "adopt", "pw"], capsys)[0] == 3
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["pool", "adopt", "pw"], capsys)
    assert code == 0 and "nothing to move" in out                    # its own pool's profile: as before
    as_human(monkeypatch)
    assert run(["pool", "adopt", "pw"], capsys)[0] == 0


def test_an_agent_may_not_add_a_profile_to_another_pool(multi, home, monkeypatch, capsys):
    before = config.config_path().read_text()
    as_agent(monkeypatch, "sw")
    for argv in (["profile", "add", "x", "--pool", "private", "--env", f"CLAUDE_CONFIG_DIR={home}/.cx"],
                 ["profile", "add", "x", "--env", f"CLAUDE_CONFIG_DIR={home}/.cx"]):          # default pool is not work
        code, out, err = run(argv, capsys)
        assert code == 3 and out == "" and "hk profile add" in err
    assert config.config_path().read_text() == before
    code, out, _ = run(["profile", "add", "x", "--pool", "work", "--env", f"CLAUDE_CONFIG_DIR={home}/.cx"], capsys)
    assert code == 0 and 'pool = "work"' in config.config_path().read_text()
    as_human(monkeypatch)
    assert run(["profile", "add", "y", "--pool", "private", "--env", f"CLAUDE_CONFIG_DIR={home}/.cy"], capsys)[0] == 0


def test_profile_and_pool_lists_show_an_agent_its_pool_only(multi, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["profile", "list"], capsys)
    assert "pw" in out and "pp" not in out.replace("pw", "") and ".claude_p" not in out and "sp" not in out.split()
    assert out.splitlines()[-1] == "2 profiles of another pool hidden"
    assert [r["name"] for r in json.loads(run(["profile", "list", "--json"], capsys)[1])] == ["pw"]
    code, out, err = run(["profile", "show", "pp"], capsys)
    assert "no profile 'pp'; configured: pw" == code and ".claude_p" not in out + err
    assert "pw" in run(["profile", "show", "pw"], capsys)[1]
    code, out, _ = run(["pool", "list"], capsys)
    assert "work" in out and "private" not in out and out.splitlines()[-1] == "2 other pools hidden"
    assert [r["pool"] for r in json.loads(run(["pool", "list", "--json"], capsys)[1])] == ["work"]
    as_human(monkeypatch)
    out = run(["pool", "list"], capsys)[1]
    assert "private" in out and "default" in out and "hidden" not in out
    assert "pp" in run(["profile", "list"], capsys)[1]


def test_profile_and_pool_lists_on_a_single_pool_install_are_unchanged(single, home, monkeypatch, capsys):
    for env in ({}, {"HERDR_ENV": "1", "HERDR_SESSION": "sa"}, {"HERDR_ENV": "1", "HERDR_SESSION": "ghost"}):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        out = run(["profile", "list"], capsys)[1]
        assert out.splitlines()[0].split() == ["name", "pool", "config", "dir", "sessions"]
        assert out.splitlines()[1].split() == ["claude_a", "default", f"{home}/.claude_a", "sa", "(implicit)"]
        assert len(out.splitlines()) == 2
        out = run(["pool", "list"], capsys)[1]
        assert [ln.split() for ln in out.splitlines()] == [["pool", "profiles", "sessions", "hq", "sees"],
                                                           ["default", "claude_a", "sa", "yes", "-"]]
        for k in env:
            monkeypatch.delenv(k)


# --- hk switch --pool, doctor ---------------------------------------------------------------------------------------

def test_a_pane_of_no_known_pool_may_not_choose_a_pool(multi, monkeypatch, capsys):
    as_agent(monkeypatch, "ghost")
    for pool in ("work", "default", "private"):
        with pytest.raises(SystemExit) as e:
            switch.pick_pool(multi, pool)
        assert e.value.code == 3
    assert "unknown" in capsys.readouterr().err
    code, out, err = run(["switch", "status", "--pool", "work"], capsys)
    assert code == 3 and "hk switch" in err
    as_human(monkeypatch)
    assert switch.pick_pool(multi, "work") == "work"
    as_agent(monkeypatch, "sw")
    assert switch.pick_pool(multi, "work") == "work"


def test_a_pane_of_no_known_pool_keeps_pool_on_a_single_pool_install(single, monkeypatch):
    as_agent(monkeypatch, "ghost")
    assert switch.pick_pool(single, "default") == "default" and switch.pick_pool(single) == "default"


def test_doctor_pool_state_check_survives_an_inbox_override_outside_the_state_dir(multi, home, monkeypatch):
    elsewhere = home / "mail"
    (elsewhere / "sw").mkdir(parents=True)
    (elsewhere / "sw" / "pending.json").write_text("{}")
    monkeypatch.setenv("HERDR_KIT_INBOX_DIR", str(elsewhere))
    rows = {}
    doctor.pools_checks(multi, lambda level, what, hint="", id=None, unlocks=None, **k: rows.update({id: (level, what)}))
    assert "pool_state_unadopted" in rows and "profile pw" in rows["pool_state_unadopted"][1]


# --- review round: hk rules refresh, hk profile add moving sessions, wording ---------------------------------------

def rules_cfg(monkeypatch, cfg):
    """`cfg` with two rules repositories (`wrepo` run by work's project, `prepo` by private's); refresh is stubbed and
    records what it ran."""
    from types import SimpleNamespace

    from herdr_kit.rules import refresh
    from herdr_kit.rules import config as rules_config
    cfg.rules = [SimpleNamespace(name="wrepo"), SimpleNamespace(name="prepo")]
    ran = []
    monkeypatch.setattr(refresh, "refresh", lambda c, repo, **kw: ran.append(repo.name) or {"repo": repo.name, "error": None})
    rows = [{"repo": n, "path": f"/{n}", "current": None, "base": None, "built_at": None, "overlays": [], "skipped": [],
             "notes": [], "error": None, "text_from": "merged", "guards_from": "merged", "sessions_on_old": []}
            for n in ("wrepo", "prepo")]
    monkeypatch.setattr(refresh, "status", lambda c: list(rows))
    where = {str(config.expand("~/wapp")): "wrepo", str(config.expand("~/papp")): "prepo"}
    monkeypatch.setattr(rules_config, "repo_for",
                        lambda c, path: SimpleNamespace(name=where[str(path)]) if str(path) in where else None)
    monkeypatch.setattr(config, "load", lambda **k: cfg)
    return ran


def test_rules_refresh_of_an_agent_touches_and_shows_its_pools_repositories_only(multi, monkeypatch, capsys):
    ran = rules_cfg(monkeypatch, multi)
    as_agent(monkeypatch, "sw")
    code, out, err = run(["rules", "refresh", "prepo"], capsys)
    assert code == 3 and ran == [] and out == "" and "prepo" in err and "pool work" in err      # not executed
    code, out, _ = run(["rules", "refresh", "wrepo"], capsys)
    assert code == 0 and ran == ["wrepo"] and "wrepo" in out and "prepo" not in out
    assert out.splitlines()[-1] == "1 rules repo of another pool hidden"
    ran.clear()
    assert run(["rules", "refresh"], capsys)[0] == 0 and ran == ["wrepo"]                        # no name: its own only
    as_agent(monkeypatch, "ghost")
    assert run(["rules", "refresh", "wrepo"], capsys)[0] == 3 and ran == ["wrepo"]
    as_human(monkeypatch)
    ran.clear()
    code, out, _ = run(["rules", "refresh"], capsys)
    assert code == 0 and ran == ["wrepo", "prepo"] and "prepo" in out and "hidden" not in out


def test_rules_refresh_of_an_unknown_repo_is_refused_as_another_pools_is(multi, monkeypatch, capsys):
    """An agent cannot tell a repository that does not exist from one of another pool: exit 3, the same words, nothing run.
    A person keeps exit 1 and the helpful text."""
    ran = rules_cfg(monkeypatch, multi)
    as_agent(monkeypatch, "sw")
    other = run(["rules", "refresh", "prepo"], capsys)
    unknown = run(["rules", "refresh", "nosuch"], capsys)
    assert other[0] == unknown[0] == 3 and other[1] == unknown[1] == "" and ran == []
    assert other[2].replace("prepo", "X") == unknown[2].replace("nosuch", "X")
    as_human(monkeypatch)
    with pytest.raises(SystemExit) as e:
        cli.main(["rules", "refresh", "nosuch"])
    assert e.value.code == "hk rules refresh: no [[rules.repo]] named 'nosuch'"


def test_rules_refresh_acts_on_the_own_pool_only_even_when_sees_widens_the_view(home, write_config, monkeypatch, capsys):
    cfg = load(home, write_config, MULTI.replace('[[pool]]\nname = "work"', '[[pool]]\nname = "work"\nsees = ["private"]'))
    ran = rules_cfg(monkeypatch, cfg)
    as_agent(monkeypatch, "sw")
    out = run(["rules", "status"], capsys)[1]
    assert "wrepo" in out and "prepo" in out and "hidden" not in out                        # seen through `sees`
    code, out, err = run(["rules", "refresh", "prepo"], capsys)
    assert code == 3 and ran == [] and out == "" and "prepo" in err                          # but not refreshed
    assert run(["rules", "refresh"], capsys)[0] == 0 and ran == ["wrepo"]                    # no name: its own pool's only
    code, out, _ = run(["rules", "refresh", "wrepo"], capsys)
    assert code == 0 and "prepo" in out                                                       # the table still shows it


def test_rules_refresh_on_a_single_pool_install_is_unchanged(single, monkeypatch, capsys):
    from types import SimpleNamespace

    from herdr_kit.rules import refresh
    ran = []
    single.rules = [SimpleNamespace(name="app")]
    monkeypatch.setattr(refresh, "refresh", lambda c, repo, **kw: ran.append(repo.name) or {"error": None})
    monkeypatch.setattr(refresh, "status", lambda c: [])
    monkeypatch.setattr(config, "load", lambda **k: single)
    for env in ({}, {"HERDR_ENV": "1", "HERDR_SESSION": "sa"}, {"HERDR_ENV": "1", "HERDR_SESSION": "ghost"}):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        assert run(["rules", "refresh", "app"], capsys)[1:] == ("no [[rules.repo]] in config.toml\n", "")
        for k in env:
            monkeypatch.delenv(k)
    assert ran == ["app"] * 3


def test_rules_status_with_nothing_visible_says_so(multi, monkeypatch, capsys):
    rules_cfg(monkeypatch, multi)
    as_agent(monkeypatch, "sd")                                  # `default` runs no project in a rules repo
    out = run(["rules", "status"], capsys)[1]
    assert out.splitlines() == ["no rules repo visible to this pool", "2 rules repos of another pool hidden"]
    as_human(monkeypatch)
    assert "prepo" in run(["rules", "status"], capsys)[1]


SD_BY_DIR = '''
[[profile]]
name = "pw"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_w" }}
[[pool]]
name = "work"
[[session]]
name = "sd"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_d" }}
projects = ["dapp"]
[[session]]
name = "sw"
profile = "pw"
projects = ["wapp"]
[[project]]
name = "dapp"
path = "{home}/dapp"
agents = ["Dee"]
[[project]]
name = "wapp"
path = "{home}/wapp"
agents = ["Wanda"]
'''


def test_an_agent_may_not_add_a_profile_that_moves_another_pools_session(home, write_config, monkeypatch, capsys):
    cfg = load(home, write_config, SD_BY_DIR)
    assert pools_pool(cfg, "sd") == "default"
    before = config.config_path().read_text()
    backups = sorted(p.name for p in config.backup_dir().glob("*")) if config.backup_dir().exists() else []
    as_agent(monkeypatch, "sw")
    code, out, err = run(["profile", "add", "x", "--pool", "work", "--env", f"CLAUDE_CONFIG_DIR={home}/.claude_d"], capsys)
    assert code == 3 and out == "" and "sd" in err and "hk profile add" in err
    assert config.config_path().read_text() == before                              # nothing written, no backup made
    assert (sorted(p.name for p in config.backup_dir().glob("*")) if config.backup_dir().exists() else []) == backups
    # a folder no session uses, and the caller's own pool's session folder, stay allowed
    code, out, _ = run(["profile", "add", "y", "--pool", "work", "--env", f"CLAUDE_CONFIG_DIR={home}/.claude_new"], capsys)
    assert code == 0
    as_human(monkeypatch)
    code, out, _ = run(["profile", "add", "z", "--pool", "work", "--env", f"CLAUDE_CONFIG_DIR={home}/.claude_d"], capsys)
    assert code == 0 and "sd (default -> work)" in out                               # a person may, as before


def pools_pool(cfg, session):
    from herdr_kit import pools
    return pools.pool_of(cfg, session)
