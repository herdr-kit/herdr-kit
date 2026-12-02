# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""HQ per pool (the pool design, "HQ per pool"): every pool that runs a
coordinator (`[[pool]] hq = true`) has an HQ project of its own, `hq` for `default` and `hq-<pool>` for any other, in a
folder of its own, run only by the sessions of its pool. One pool is today's single HQ, byte for byte."""
import json

import pytest

from herdr_kit import cli, config, doctor, herdr, inbox, pooladopt, pools, reconcile
from herdr_kit import map as setup_map
from herdr_kit.rules import refresh

MULTI = '''
[features]
hq = true
[hq]
agent_args = ["--verbose"]
model = "sonnet"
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
hq = true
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
name = "sw2"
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
[features]
hq = true
[[session]]
name = "sd"
projects = ["dapp"]
[[project]]
name = "dapp"
path = "{home}/dapp"
agents = ["Dee"]
'''

ONLY_WORK = '''
[features]
hq = true
[[profile]]
name = "pw"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_w" }}
[[pool]]
name = "work"
hq = true
[[session]]
name = "sw"
profile = "pw"
projects = ["wapp"]
[[project]]
name = "wapp"
path = "{home}/wapp"
agents = ["Wanda"]
'''


def load(home, write_config, text, **kw):
    for d in ("dapp", "wapp", "papp"):
        (home / d).mkdir(exist_ok=True)
    write_config(text.format(home=home))
    return config.load(**kw)


@pytest.fixture
def multi(home, write_config):
    return load(home, write_config, MULTI)


@pytest.fixture
def single(home, write_config):
    return load(home, write_config, SINGLE)


def as_agent(monkeypatch, session):
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", session)


# --- the projects --------------------------------------------------------------------------------------------------

def test_one_pool_has_the_single_hq_as_before(home, write_config, single):
    assert [p.name for p in single.projects] == ["hq", "dapp"]
    hq = single.project("hq")
    assert hq.sessions == ["*"] and hq.path == str(single.hq_dir) and hq.agents == ["HQ"] and hq.builtin
    assert hq.coordinates == "default" and [p.name for p in single.hq_projects()] == ["hq"]
    assert single.session("sd").projects == ["hq", "dapp"] and "hq" in single.session("sd").autostart
    assert pools.project_pools(single, hq) == ["default"]
    # every session of one pool (here `work`, with `default` empty) still has the one `hq` of before
    only = load(home, write_config, ONLY_WORK)
    assert [p.name for p in only.projects] == ["hq", "wapp"] and only.project("hq").sessions == ["*"]
    assert only.project("hq").path == str(only.hq_dir) and only.session("sw").projects == ["hq", "wapp"]
    assert not pools.multi(only)


def test_each_pool_with_hq_true_gets_its_own_hq_project_limited_to_its_sessions(home, multi):
    assert [p.name for p in multi.projects] == ["hq", "hq-work", "dapp", "wapp", "papp"]
    dhq, whq = multi.project("hq"), multi.project("hq-work")
    assert dhq.sessions == ["sd"] and dhq.path == str(multi.hq_dir) and dhq.agents == ["HQ"] and dhq.coordinates == "default"
    assert whq.sessions == ["sw", "sw2"] and whq.agents == ["hq-work"] and whq.coordinates == "work" and whq.builtin
    assert whq.path == str(home / ".local" / "share" / "herdr-kit" / "pools" / "work" / "hq")
    assert [p.name for p in multi.hq_projects()] == ["hq", "hq-work"]
    assert multi.session("sd").projects == ["hq", "dapp"]
    assert multi.session("sw").projects == ["hq-work", "wapp"] and multi.session("sw2").projects == ["hq-work", "wapp"]
    assert multi.session("sp").projects == ["papp"]
    assert all("hq-work" in multi.session(s).autostart for s in ("sw", "sw2"))
    assert "hq-work" not in multi.session("sd").autostart and "hq" not in multi.session("sw").autostart
    # the wall places an HQ through the sessions that run it
    assert pools.project_pools(multi, whq) == ["work", "work"] and pools.project_pools(multi, dhq) == ["default"]
    assert pools.pool_of(multi, "sw") == "work"


def test_pool_without_hq_has_none(home, write_config, multi):
    # `private` exists and has a session (sp runs papp), but has no `hq = true`: no project, while `work` has its own
    assert multi.pool("private") is not None and not multi.pool("private").hq
    assert pools.pool_of(multi, "sp") == "private" and multi.session("sp").projects == ["papp"]
    assert multi.project("hq-private") is None and multi.project("hq-default") is None
    assert multi.project("hq-work") is not None and [p.coordinates for p in multi.hq_projects()] == ["default", "work"]
    off = load(home, write_config, MULTI.replace("[features]\nhq = true", "[features]\nhq = false"))
    assert off.hq_projects() == [] and [p.name for p in off.projects] == ["dapp", "wapp", "papp"]
    # a declared default pool without a coordinator has none either (no HQ for the one pool that always had it)
    noq = load(home, write_config, MULTI.replace('[[pool]]\nname = "work"',
                                                  '[[pool]]\nname = "default"\nhq = false\n[[pool]]\nname = "work"'))
    assert [p.name for p in noq.hq_projects()] == ["hq-work"]


def test_hq_settings_apply_to_every_hq(multi):
    for name in ("hq", "hq-work"):
        p = multi.project(name)
        assert p.agent_args == ["--verbose"] and p.models[p.agents[0]][0] == "sonnet"
    assert multi.project("wapp").agent_args == multi.agent_args


def test_a_pool_name_too_long_for_a_project_name_is_refused(home, write_config):
    long = "p" * 29
    text = MULTI.replace('name = "work"', f'name = "{long}"').replace('pool = "work"', f'pool = "{long}"')
    with pytest.raises(config.ConfigError, match=rf"hq-{long}"):
        load(home, write_config, text)


def test_a_project_named_like_an_hq_is_a_duplicate(home, write_config):
    text = MULTI + '[[project]]\nname = "hq-work"\npath = "{home}/wapp"\n'
    with pytest.raises(config.ConfigError, match="hq-work' is defined more than once"):
        load(home, write_config, text)


# --- hk start, folders, adopt -------------------------------------------------------------------------------------

def started(fake_herdr):
    return sorted(c["args"][2] for c in fake_herdr.calls() if c["args"][:2] == ["agent", "start"])


def test_hk_start_hq_pool_works_like_hk_start_hq(home, write_config, fake_herdr):
    load(home, write_config, MULTI)
    fake_herdr.set({"sessions": {s: {"running": True, "agents": [], "workspaces": []}
                                 for s in ("sd", "sw", "sw2", "sp")}})
    cli.main(["start", "--session", "sw", "hq-work"])
    assert started(fake_herdr) == ["hq-work"]
    assert (home / ".local/share/herdr-kit/pools/work/hq/AGENTS.md").exists()
    assert (home / ".local/share/herdr-kit/pools/work/hq/CLAUDE.md").exists()
    cli.main(["start", "--session", "sd", "hq"])
    assert started(fake_herdr) == ["hq", "hq-work"]
    assert not (home / ".local/share/herdr-kit/pools/private").exists()
    # a session of another pool does not run it
    fake_herdr.calls()
    cli.main(["start", "--session", "sp", "hq-work"])
    assert started(fake_herdr) == ["hq", "hq-work"]


def test_hq_folders_are_made_for_the_hqs_of_this_host_only(home, write_config, fake_herdr):
    (home / ".config" / "herdr-kit").mkdir(parents=True, exist_ok=True)
    (home / ".config" / "herdr-kit" / "machine.toml").write_text('[machine]\nsessions = ["sw"]\n')
    cfg = load(home, write_config, "version = 2\n" + BOTH)
    assert [s.name for s in cfg.sessions] == ["sw"] and "hq-private" in {p.name for p in cfg.hq_projects()}
    fake_herdr.set({"sessions": {"sw": {"running": True, "agents": [], "workspaces": []}}})
    reconcile.reconcile(cfg, cfg.session("sw"), no_start=True)
    data = home / ".local/share/herdr-kit/pools"
    assert (data / "work/hq/AGENTS.md").exists() and (data / "work/hq/CLAUDE.md").exists()
    assert not (data / "private").exists()              # an HQ no session of this host runs gets no folder


def test_hq_dir_is_data_not_state(home, multi):
    """`hk pool adopt` moves state; an HQ folder is a working directory and is never part of it."""
    assert config.pool_hq_dir("work") == home / ".local/share/herdr-kit/pools/work/hq"
    assert config.pool_state("work") != config.pool_hq_dir("work").parent
    assert "hq-work" in pooladopt.agents_of(multi, multi.session("sw"))
    assert "hq" not in pooladopt.agents_of(multi, multi.session("sw"))
    assert "hq" in pooladopt.agents_of(multi, multi.session("sd"))
    with pytest.raises(ValueError):
        config.pool_hq_dir("../x")


# --- the wall -----------------------------------------------------------------------------------------------------

def test_hq_row_is_hidden_from_an_agent_of_another_pool_and_grouped_for_a_human(multi, monkeypatch, capsys):
    as_agent(monkeypatch, "sp")
    m = setup_map.build(multi, who=pools.caller(multi))
    assert [p["name"] for p in m["projects"]] == ["papp"] and m["hidden"]["projects"] == 4
    as_agent(monkeypatch, "sw")
    m = setup_map.build(multi, who=pools.caller(multi))
    assert [p["name"] for p in m["projects"]] == ["hq-work", "wapp"]
    assert cli.main(["map", "--section", "projects"]) == 0
    out = capsys.readouterr().out
    assert "hq-work" in out and "papp" not in out and "dapp" not in out
    assert not any(ln.startswith("- hq (") for ln in out.splitlines())
    monkeypatch.delenv("HERDR_ENV")
    monkeypatch.delenv("HERDR_SESSION")
    assert cli.main(["map", "--section", "projects"]) == 0
    lines = capsys.readouterr().out.splitlines()
    work = lines.index("[pool work]")
    assert lines.index("[pool default]") < work < lines.index("[pool private]")
    row = next(i for i, ln in enumerate(lines) if ln.startswith("- hq-work"))
    assert work < row < lines.index("[pool private]")
    assert next(i for i, ln in enumerate(lines) if ln.startswith("- hq (")) < work


def test_an_hq_agent_is_a_session_of_its_pool_for_the_wall(multi):
    sw = pools.Caller("agent", "sw", "work")
    assert pools.crossing(multi, "sw", "sd", "send") and pools.crossing(multi, "sw", "sp", "send")
    assert pools.crossing(multi, "sw", "sw2", "send") is None
    assert not pools.sees(multi, sw, "default") and pools.sees(multi, sw, "work")
    assert pools.visible(multi, sw, multi.projects, lambda p: pools.project_pools(multi, p))[0] \
        == [multi.project("hq-work"), multi.project("wapp")]


def test_hq_row_is_in_the_status_view_of_its_pool_only(multi, monkeypatch, capsys):
    def agents(s):
        return [{"agent": "claude", "name": "hq-work" if s == "sw" else f"{s}-dev", "pane_id": f"{s}:p1",
                 "agent_status": "working", "workspace_id": f"{s}:w", "agent_session": {"value": f"sid-{s}"}}]

    def result(s, *a, **k):
        if a[:2] == ("agent", "list"):
            return {"agents": agents(s)}
        if a[:2] == ("workspace", "list"):
            return {"workspaces": [{"workspace_id": f"{s}:w", "label": "hq-work" if s == "sw" else f"{s}-project"}]}
        return {}
    monkeypatch.setattr(herdr, "sessions", lambda: {n: {"running": True} for n in ("sd", "sw", "sw2", "sp")})
    monkeypatch.setattr(herdr, "result", result)
    monkeypatch.setattr("herdr_kit.restart.claude_process",
                        lambda s, pane: {"argv": ["claude", "--model", "opus", "--effort", "medium"], "pid": 7})
    as_agent(monkeypatch, "sp")
    assert cli.main(["status"]) == 0
    assert "hq-work" not in capsys.readouterr().out
    as_agent(monkeypatch, "sw")
    assert cli.main(["status"]) == 0
    assert "hq-work" in capsys.readouterr().out
    monkeypatch.delenv("HERDR_ENV")
    monkeypatch.delenv("HERDR_SESSION")
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert out.index("[pool work]") < out.index("hq-work")


# --- the rules refresh wake ----------------------------------------------------------------------------------------

def sent_to(monkeypatch):
    sent = []
    monkeypatch.setattr(inbox, "send", lambda to, body, **kw: sent.append(to) or ({}, None))
    from herdr_kit import compact
    monkeypatch.setattr(compact, "alarm", lambda sname, text: None)
    return sent


def test_rules_refresh_wakes_the_hq_of_the_pool_that_uses_the_repo(home, write_config, monkeypatch):
    cfg = load(home, write_config, MULTI)
    sent = sent_to(monkeypatch)
    refresh.default_notify(cfg, session="sw")("rules: own/app #7 overlaid")
    assert sent == ["sw/hq-work"]
    refresh.default_notify(cfg, session="sd")("rules: own/app #7 overlaid")
    assert sent == ["sw/hq-work", "sd/HQ"]
    refresh.default_notify(cfg, session="sp")("rules: own/app #7 overlaid")      # `private` runs no HQ
    assert sent == ["sw/hq-work", "sd/HQ"]
    refresh.default_notify(cfg, session="ghost")("rules: own/app #7 overlaid")   # not a configured session
    refresh.default_notify(cfg)("rules: own/app #7 overlaid")                    # no repo, no session: no pool known
    assert sent == ["sw/hq-work", "sd/HQ"]


def test_rules_refresh_of_a_repo_wakes_only_the_pools_that_run_a_project_in_it(home, write_config, monkeypatch):
    cfg = load(home, write_config, MULTI)
    cfg.rules = [type("R", (), {"name": "app", "path": home / "wapp"})()]
    monkeypatch.setattr("herdr_kit.rules.config.repo_for",
                        lambda c, path: cfg.rules[0] if str(path) == str(home / "wapp") else None)
    sent = sent_to(monkeypatch)
    refresh.default_notify(cfg, repo=cfg.rules[0])("rules: app #7 overlaid")
    assert sent == ["sw/hq-work"]


def test_rules_refresh_on_a_single_pool_install_is_unchanged(single, monkeypatch):
    sent = sent_to(monkeypatch)
    refresh.default_notify(single)("rules: own/app #7 overlaid")
    refresh.default_notify(single, session="sd")("rules: own/app #7 overlaid")
    refresh.default_notify(single, session="ghost")("rules: own/app #7 overlaid")
    assert sent == ["sd/HQ"] * 3


def test_adopt_finds_the_hq_of_a_single_non_default_pool(home, write_config):
    """All sessions in `work`, `default` empty: the one coordinator is `hq`, and its state file is still found."""
    cfg = load(home, write_config, ONLY_WORK)
    assert [p.name for p in cfg.hq_projects()] == ["hq"] and cfg.pool("work").hq
    assert pooladopt.hq_agent(cfg, "work") == "hq" and pooladopt.hq_agent(cfg, "default") == "hq"
    assert "hq" in pooladopt.agents_of(cfg, cfg.session("sw")) and "hq-work" not in pooladopt.agents_of(cfg, cfg.session("sw"))
    multi_cfg = load(home, write_config, MULTI)
    assert pooladopt.hq_agent(multi_cfg, "work") == "hq-work" and pooladopt.hq_agent(multi_cfg, "default") == "hq"
    assert pooladopt.hq_agent(multi_cfg, "private") is None


# --- doctor --------------------------------------------------------------------------------------------------------

def memory(home, projects):
    p = home / ".config" / "example" / "shared-memory.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"root": "~/.local/state/example/claude-memory", "mode": "link", "projects": projects}))


def hq_rows(cfg):
    rows = {}
    doctor.pools_checks(cfg, lambda level, what, hint="", id=None, unlocks=None, **k: rows.update({id: (level, what, hint)}))
    return rows


BOTH = MULTI.replace('[[pool]]\nname = "private"', '[[pool]]\nname = "private"\nhq = true')


def test_hq_memory_link_is_per_pool(home, write_config):
    cfg = load(home, write_config, BOTH)
    assert [p.name for p in cfg.hq_projects()] == ["hq", "hq-work", "hq-private"]
    memory(home, {"~/.local/share/herdr-kit": {"mode": "link"}})        # one entry over both pools' folders
    level, what, hint = hq_rows(cfg)["pool_hq_memory"]
    assert level == doctor.WARN and "hq-work" in what and "hq-private" in what and "herdr-kit" in what
    assert "default" not in what.replace("herdr-kit", "")               # the default pool's HQ is elsewhere
    assert "own" in hint
    memory(home, {"~/.local/share/herdr-kit/pools/work/hq": {"mode": "link"},
                  "~/.local/share/herdr-kit/pools/private/hq": {"mode": "link"}})
    assert "pool_hq_memory" not in hq_rows(cfg)                          # one entry per pool: as it should be
    memory(home, {"~/.local/share/herdr-kit/pools/work/hq": {"canonical": "~/mem/hq"},
                  "~/.local/share/herdr-kit/pools/private/hq": {"canonical": "~/mem/hq"}})
    level, what, _ = hq_rows(cfg)["pool_hq_memory"]                      # two entries, one memory folder
    assert level == doctor.WARN and "hq-work" in what and "hq-private" in what and "mem/hq" in what


def test_hq_memory_link_check_is_quiet_without_a_file_and_on_one_pool(home, write_config, single):
    cfg = load(home, write_config, BOTH)
    assert "pool_hq_memory" not in hq_rows(cfg)                          # no shared-memory.json
    p = home / ".config" / "example" / "shared-memory.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("not json")
    assert "pool_hq_memory" not in hq_rows(cfg)
    memory(home, {"~/.local/share/herdr-kit": {}, "~/.local/state/herdr-kit/hq": {"mode": "link"}})
    assert "pool_hq_memory" in hq_rows(cfg)
    assert "pool_hq_memory" not in hq_rows(single)                       # one HQ, nothing to share between pools
    memory(home, {"~/.local/share/herdr-kit": {}})
    assert hq_rows(single) == {}


def test_an_agent_of_one_pool_does_not_see_the_shared_memory_row(home, write_config, monkeypatch, capsys):
    """The row names the coordinators of several pools: a person reads it in `hk doctor`, an agent of one of them does not."""
    load(home, write_config, BOTH)
    memory(home, {"~/.local/share/herdr-kit": {"mode": "link"}})             # one entry over both pools' folders
    monkeypatch.setattr(doctor.herdr, "version", lambda: None)               # no Herdr on this host: the pool rows still run

    def shown():
        cli.main(["doctor", "--json"])
        out = capsys.readouterr().out
        return out, {row["id"] for row in json.loads(out)["checks"]}

    out, ids = shown()                                                       # a person
    assert "pool_hq_memory" in ids and "hq-private" in out
    as_agent(monkeypatch, "sw")                                              # an agent of pool work
    out, ids = shown()
    assert "pool_hq_memory" not in ids
    assert "hq-private" not in out


def test_doctor_says_a_pool_hq_needs_the_hq_feature(home, write_config):
    cfg = load(home, write_config, MULTI.replace("[features]\nhq = true", "[features]\nhq = false"))
    level, what, hint = hq_rows(cfg)["pool_hq_off"]
    assert level == doctor.WARN and "work" in what and "[features]" in hint
    assert "pool_hq_off" not in hq_rows(load(home, write_config, MULTI))


def host_only(home, *names):
    (home / ".config" / "herdr-kit").mkdir(parents=True, exist_ok=True)
    (home / ".config" / "herdr-kit" / "machine.toml").write_text(
        "version = 2\n[machine]\nsessions = [" + ", ".join(f'"{n}"' for n in names) + "]\n")


def host_hqs(cfg):
    """The coordinator projects a session of this host runs."""
    return [p.name for p in cfg.hq_projects() if any("*" in p.sessions or s.name in p.sessions for s in cfg.sessions)]


def test_hq_targets_and_multi_agree_with_a_partial_machine_toml(home, write_config):
    """One host runs one session: the wall is a property of the whole config, so a partial host is still multi-pool."""
    text = "version = 2\n" + MULTI
    without = text.replace('[[pool]]\nname = "work"\nhq = true', '[[pool]]\nname = "work"')
    assert without != text
    for body, expect in ((text, ["hq-work"]), (without, [])):
        host_only(home, "sw")
        cfg = load(home, write_config, body)
        assert [s.name for s in cfg.sessions] == ["sw"]
        assert pools.multi(cfg) is True
        assert host_hqs(cfg) == expect        # never a lone default hq over both pools
    host_only(home, "sd")                                           # the default pool's host: still several pools
    cfg = load(home, write_config, text)
    assert pools.multi(cfg) is True
    assert host_hqs(cfg) == ["hq"]


def test_a_single_pool_config_with_a_partial_host_stays_single(home, write_config):
    text = "version = 2\n" + SINGLE.replace('[[session]]\nname = "sd"', '[[session]]\nname = "se"\nprojects = ["dapp"]\n'
                                           '[[session]]\nname = "sd"')
    host_only(home, "sd")
    cfg = load(home, write_config, text)
    assert [s.name for s in cfg.sessions] == ["sd"]
    assert pools.multi(cfg) is False
    assert host_hqs(cfg) == ["hq"]


def test_multi_pool_with_features_hq_on_warns_for_a_pool_without_a_coordinator(home, write_config):
    cfg = load(home, write_config, MULTI)                     # work has hq, private has sessions and none
    level, what, hint = hq_rows(cfg)["pool_hq_missing"]
    assert level == doctor.WARN
    assert what == "pools: private runs sessions but no coordinator ([[pool]] hq = true to add one)"
    assert "hq = true" in hint
    assert "pool_hq_missing" not in hq_rows(load(home, write_config, BOTH))            # every pool has one
    assert "pool_hq_missing" not in hq_rows(load(home, write_config, SINGLE))
    assert "pool_hq_missing" not in hq_rows(load(home, write_config, ONLY_WORK))       # one pool: no wall
    off = MULTI.replace("[features]\nhq = true", "[features]\nhq = false")
    assert "pool_hq_missing" not in hq_rows(load(home, write_config, off))             # pool_hq_off says it


def test_a_default_pool_without_sessions_never_counts_for_the_coordinator_warning(home, write_config):
    # default hq = true (its default) but nobody is in it: no coordinator for it, and it is not named as missing
    text = MULTI.replace('[[session]]\nname = "sd"\nprofile = "pd"\nprojects = ["dapp"]\n', "")
    assert text != MULTI
    cfg = load(home, write_config, text)
    assert [p.name for p in cfg.hq_projects()] == ["hq-work"]
    assert hq_rows(cfg)["pool_hq_missing"][1] == (
        "pools: private runs sessions but no coordinator ([[pool]] hq = true to add one)")
    both = text.replace('[[pool]]\nname = "private"', '[[pool]]\nname = "private"\nhq = true')
    assert "pool_hq_missing" not in hq_rows(load(home, write_config, both))


def test_pool_hq_off_still_warns_when_the_feature_is_off(home, write_config):
    cfg = load(home, write_config, MULTI.replace("[features]\nhq = true", "[features]\nhq = false"))
    level, what, hint = hq_rows(cfg)["pool_hq_off"]
    assert level == doctor.WARN and "work" in what and "[features]" in hint
    assert "pool_hq_missing" not in hq_rows(cfg)


def test_an_explicit_hq_of_another_pool_in_projects_is_left_out(home, write_config):
    """`sessions =` never gave a session the coordinator of another pool; naming it in `projects =` does not either, and
    doctor says so (without naming the other pool to an agent that does not see it)."""
    text = BOTH.replace('name = "sw"\nprofile = "pw"\nprojects = ["wapp"]',
                        'name = "sw"\nprofile = "pw"\nprojects = ["wapp", "hq-private"]')
    assert text != BOTH
    cfg = load(home, write_config, text)
    assert "hq-private" not in cfg.session("sw").projects and "hq-work" in cfg.session("sw").projects
    assert "hq-private" in cfg.session("sp").projects
    level, what, hint = hq_rows(cfg)["pool_hq_listed"]
    assert level == doctor.WARN and "session sw lists hq-private, the coordinator of pool private" in what
    assert "pool_hq_listed" not in hq_rows(load(home, write_config, BOTH))


# --- the wall over the two coordinator rows --------------------------------------------------------------------------

def doctor_ids(monkeypatch, session):
    """The ids of the rows `hk doctor` shows the caller (an agent in `session`, or a person for None), the hidden count."""
    monkeypatch.setattr(doctor.herdr, "version", lambda: None)             # no Herdr on this host: the pool rows still run
    if session:
        as_agent(monkeypatch, session)
    else:
        monkeypatch.delenv("HERDR_ENV", raising=False)
    cfg = config.load(check_paths=False)
    report = doctor.collect(False, None, who=pools.caller(cfg))
    return {c["id"]: c["what"] for c in report["checks"]}, report.get("hidden", 0)


def test_pool_hq_missing_names_a_pool_only_to_a_caller_that_sees_it(home, write_config, monkeypatch):
    load(home, write_config, MULTI)                                         # `private` runs sessions and has no coordinator
    rows, hidden = doctor_ids(monkeypatch, None)
    assert "private" in rows["pool_hq_missing"] and hidden == 0             # a person reads it
    rows, hidden = doctor_ids(monkeypatch, "sw")                            # an agent of pool work does not
    assert "pool_hq_missing" not in rows and hidden >= 1
    assert "pools: private" not in " ".join(rows.values())
    rows, _ = doctor_ids(monkeypatch, "sp")                                 # the agent of that pool does
    assert "private" in rows["pool_hq_missing"]


def test_pool_hq_listed_names_two_pools_and_is_hidden_from_an_agent_that_sees_only_one(home, write_config, monkeypatch):
    load(home, write_config, BOTH.replace('name = "sw"\nprofile = "pw"\nprojects = ["wapp"]',
                                          'name = "sw"\nprofile = "pw"\nprojects = ["wapp", "hq-private"]'))
    rows, _ = doctor_ids(monkeypatch, None)
    assert "session sw lists hq-private, the coordinator of pool private" in rows["pool_hq_listed"]
    for session in ("sw", "sp"):                                            # the row names work and private: neither sees both
        rows, hidden = doctor_ids(monkeypatch, session)
        assert "pool_hq_listed" not in rows and hidden >= 1
        assert "lists hq-private" not in " ".join(rows.values()), session
