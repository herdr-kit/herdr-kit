# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The pool wall over read-only views (hk map, status, models, context, usage, inbox list and inbox read --as): an
agent sees its own pool (and the pools its pool's `sees` lists), a human sees every pool grouped by pool, a view that
hides something says so in one line, and a single-pool install prints exactly what it printed before."""
import json

import pytest

from herdr_kit import cli, config, herdr, inbox, pools, usage
from herdr_kit import map as setup_map

NOW = 1_800_000_000
INPUT = {"rate_limits": {"five_hour": {"used_percentage": 20, "resets_at": NOW + 3600},
                         "seven_day": {"used_percentage": 40, "resets_at": str(NOW + 86400)}}}

MULTI = '''
[defaults]
model = "opus"
effort = "medium"
[[profile]]
name = "w"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_w" }}
[[profile]]
name = "p"
pool = "private"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_p" }}
[[pool]]
name = "work"
sees = {sees}
[[session]]
name = "sw"
profile = "w"
projects = ["wapp"]
[[session]]
name = "sp"
profile = "p"
projects = ["papp"]
[[project]]
name = "wapp"
path = "{home}/wapp"
agents = ["Sw-Dev"]
[[project]]
name = "papp"
path = "{home}/papp"
agents = ["Sp-Dev"]
'''

SINGLE = '''
[[session]]
name = "sa"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_a" }}
projects = ["app"]
[[session]]
name = "sb"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_b" }}
projects = ["app"]
[[project]]
name = "app"
path = "{home}/app"
agents = ["Dev"]
'''


def load(home, write_config, text, sees="[]"):
    write_config(text.format(home=home, sees=sees))
    return config.load(check_paths=False)


@pytest.fixture
def multi(home, write_config):
    return load(home, write_config, MULTI)


@pytest.fixture
def widened(home, write_config):
    return load(home, write_config, MULTI, sees='["private"]')


@pytest.fixture
def single(home, write_config):
    return load(home, write_config, SINGLE)


def as_agent(monkeypatch, session):
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", session)


def fleet(monkeypatch, names):
    """Every named session runs one claude agent `<session>-dev` in a workspace named after its project."""
    def agents(s):
        return [{"agent": "claude", "name": f"{s}-dev", "pane_id": f"{s}:p1", "agent_status": "working",
                 "workspace_id": f"{s}:w", "agent_session": {"value": f"sid-{s}"}}]

    def result(s, *a, **k):
        if a[:2] == ("agent", "list"):
            return {"agents": agents(s)}
        if a[:2] == ("workspace", "list"):
            return {"workspaces": [{"workspace_id": f"{s}:w", "label": f"{s}-project"}]}
        return {}
    monkeypatch.setattr(herdr, "sessions", lambda: {n: {"running": True} for n in names})
    monkeypatch.setattr(herdr, "result", result)
    monkeypatch.setattr("herdr_kit.restart.claude_process",
                        lambda s, pane: {"argv": ["claude", "--model", "opus", "--effort", "medium"], "pid": 7})


# --- pools.visible, groups and hidden_line -----------------------------------------------------------------------

def test_visible_splits_rows_by_what_the_caller_sees(multi, widened):
    rows = [("sw", 1), ("sp", 2), ("sw", 3)]
    pool_of = lambda r: pools.pool_of(multi, r[0])     # noqa: E731
    work = pools.Caller("agent", "sw", "work")
    assert pools.visible(multi, work, rows, pool_of) == ([("sw", 1), ("sw", 3)], 1)
    assert pools.visible(widened, work, rows, lambda r: pools.pool_of(widened, r[0])) == (rows, 0)
    assert pools.visible(multi, pools.Caller("human", None, None), rows, pool_of) == (rows, 0)
    assert pools.visible(multi, pools.Caller("unknown", "ghost", None), rows, pool_of) == ([], 3)


def test_visible_takes_several_pools_per_row_and_hides_a_row_without_one_from_agents(multi):
    work = pools.Caller("agent", "sw", "work")
    assert pools.visible(multi, work, ["a", "b", "c"], {"a": ["private", "work"], "b": ["private"], "c": []}.get) \
        == (["a"], 2)
    assert pools.visible(multi, work, ["a"], lambda r: None) == ([], 1)


def test_visible_hides_nothing_on_a_single_pool_install(single):
    unknown = pools.Caller("unknown", "ghost", None)
    assert pools.visible(single, unknown, [1, 2], lambda r: None) == ([1, 2], 0)


def test_hidden_line():
    assert pools.hidden_line(0) == "" and pools.hidden_line(0, "session") == ""
    assert pools.hidden_line(3) == "3 projects of another pool hidden"
    assert pools.hidden_line(1) == "1 project of another pool hidden"
    assert pools.hidden_line(2, "session") == "2 sessions of another pool hidden"


def test_groups_are_headed_only_for_a_human_on_a_multi_pool_install(multi, single):
    rows = ["sp", "sw", "ghost", "sp2"]
    pool_of = lambda r: pools.pool_of(multi, r.rstrip("2"))     # noqa: E731
    human = pools.Caller("human", None, None)
    assert pools.groups(multi, human, rows, pool_of) == [
        ("[pool work]", ["sw"]), ("[pool private]", ["sp", "sp2"]), ("[no pool]", ["ghost"])]
    assert pools.groups(multi, pools.Caller("agent", "sw", "work"), rows, pool_of) == [(None, rows)]
    assert pools.groups(single, human, ["x"], lambda r: "default") == [(None, ["x"])]


# --- hk map ------------------------------------------------------------------------------------------------------

def test_map_for_an_agent_shows_its_pool_only(multi, home, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    monkeypatch.setattr(herdr, "session_states", lambda: {"sw": True, "sp": True, "stray": False})
    m = setup_map.build(multi, who=pools.caller(multi))
    assert [p["name"] for p in m["projects"]] == ["wapp"] and m["projects"][0]["sessions"] == ["sw"]
    assert [p["dir"] for p in m["profiles"]] == [str(home / ".claude_w")]
    assert m["platform"]["herdr_sessions"] == {"running": ["sw"], "stopped": []}
    assert m["hidden"] == {"projects": 1, "profiles": 1, "sessions": 2}
    assert cli.main(["map"]) == 0
    out = capsys.readouterr().out
    assert "wapp" in out and "papp" not in out and ".claude_p" not in out
    assert out.splitlines()[-3:] == ["1 project of another pool hidden", "1 profile of another pool hidden",
                                     "2 sessions of another pool hidden"]
    assert cli.main(["map", "--section", "projects", "--json"]) == 0
    j = json.loads(capsys.readouterr().out)
    assert [p["name"] for p in j["projects"]] == ["wapp"] and j["hidden"] == {"projects": 1}


def test_map_json_obeys_the_wall_too(multi, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    assert cli.main(["map", "--json"]) == 0
    text = capsys.readouterr().out
    assert "papp" not in text and ".claude_p" not in text and '"hidden"' in text


def test_map_for_an_agent_with_sees_shows_both_pools_and_no_hidden_line(widened, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    assert cli.main(["map", "--section", "projects"]) == 0
    out = capsys.readouterr().out
    assert "wapp" in out and "papp" in out and "hidden" not in out
    assert "hidden" not in setup_map.build(widened, who=pools.caller(widened))


def test_map_for_a_human_shows_every_pool_grouped_by_pool(multi, capsys):
    assert cli.main(["map", "--section", "projects"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[:2] == ["## projects", "[pool work]"] and out.index("[pool private]") > out.index("[pool work]")
    assert out.index([ln for ln in out if "wapp" in ln][0]) < out.index("[pool private]")
    assert out.index([ln for ln in out if "papp" in ln][0]) > out.index("[pool private]")
    assert not any("hidden" in ln for ln in out)


def test_map_on_a_single_pool_install_is_unchanged(single, home, monkeypatch, capsys):
    monkeypatch.setattr(herdr, "session_states", lambda: {"sa": True, "sb": False})
    want = {"projects": f"## projects\n- app ({home}/app); agents Dev; sessions sa, sb\n",
            "profiles": f"## profiles\n- profile {home}/.claude_a\n- profile {home}/.claude_b\n",
            "platform": "## platform\noperator: none — run platform actions yourself with hk\n"
                        "Herdr sessions running: sa; stopped: sb (address agents in a running one)\n"}
    for env in ({}, {"HERDR_ENV": "1", "HERDR_SESSION": "sa"}, {"HERDR_ENV": "1", "HERDR_SESSION": "ghost"}):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        for section, text in want.items():
            assert cli.main(["map", "--section", section]) == 0
            assert capsys.readouterr().out == text
        m = setup_map.build(single, who=pools.caller(single))
        assert "hidden" not in m and all("pool" not in r for r in m["projects"] + m["profiles"])
        assert cli.main(["map", "--json"]) == 0
        assert "hidden" not in json.loads(capsys.readouterr().out)
        for k in env:
            monkeypatch.delenv(k)


# --- hk status ---------------------------------------------------------------------------------------------------

def test_status_for_an_agent_shows_its_pool_only(multi, monkeypatch, capsys):
    fleet(monkeypatch, ["sw", "sp"])
    as_agent(monkeypatch, "sw")
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "sw " in out and "sw-dev" in out and "sp" not in out and "sp-dev" not in out
    assert out.splitlines()[-1] == "1 session of another pool hidden"


def test_status_for_an_agent_with_sees_shows_both(widened, monkeypatch, capsys):
    fleet(monkeypatch, ["sw", "sp"])
    as_agent(monkeypatch, "sw")
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "sw-dev" in out and "sp-dev" in out and "hidden" not in out


def test_status_for_a_human_groups_by_pool(multi, monkeypatch, capsys):
    fleet(monkeypatch, ["sw", "sp"])
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert out.index("[pool work]") < out.index("sw-dev") < out.index("[pool private]") < out.index("sp-dev")
    assert "hidden" not in out


def test_status_names_no_agent_of_another_pool_in_the_compact_line(multi, monkeypatch, capsys):
    from herdr_kit import compact
    fleet(monkeypatch, ["sw", "sp"])
    state = {"sw/sw:p1": {"agent": "sw-dev", "last": {"at": 1, "action": "soft", "ctx_before": 1000}},
             "sp/sp:p1": {"agent": "sp-dev", "last": {"at": 2, "action": "hard", "ctx_before": 2000}, "failed": 1}}
    monkeypatch.setattr(compact, "read_state", lambda: state)
    monkeypatch.setattr(compact, "pid_alive", lambda: 1)
    monkeypatch.setattr(multi, "compact", {**multi.compact, "enabled": True})
    monkeypatch.setattr(config, "load", lambda **k: multi)
    as_agent(monkeypatch, "sw")
    line = compact.summary(multi, sessions={"sw"})
    assert "sw-dev" in line and "sp-dev" not in line and "alarm" not in line
    assert "sp-dev" in compact.summary(multi) and "alarm" in compact.summary(multi)


def test_status_on_a_single_pool_install_is_unchanged(single, monkeypatch, capsys):
    fleet(monkeypatch, ["sa", "sb"])
    assert cli.main(["status"]) == 0
    human = capsys.readouterr().out
    assert human == ("sa            1 agent(s)   ⟳ working 1\n"
                     "    ⟳ sa-dev                 working  sa-project\n"
                     "sb            1 agent(s)   ⟳ working 1\n"
                     "    ⟳ sb-dev                 working  sb-project\n")
    as_agent(monkeypatch, "sa")
    assert cli.main(["status"]) == 0
    assert capsys.readouterr().out == human


# --- hk models ---------------------------------------------------------------------------------------------------

def test_models_for_an_agent_shows_its_pool_only_and_exits_on_its_own_rows(multi, monkeypatch, capsys):
    fleet(monkeypatch, ["sw", "sp"])
    as_agent(monkeypatch, "sw")
    monkeypatch.setattr("herdr_kit.restart.claude_process", lambda s, pane: (
        {"argv": ["claude", "--model", "opus", "--effort", "medium"], "pid": 7} if s == "sw" else
        {"argv": ["claude"], "pid": 8}))        # sp's agent has no model: a problem, but not one this caller sees
    assert cli.main(["models"]) == 0
    out = capsys.readouterr().out
    assert "sw/sw-dev" in out and "sp/" not in out
    assert out.splitlines()[-1] == "1 session of another pool hidden"


def test_models_for_an_agent_with_sees_and_for_a_human(widened, monkeypatch, capsys):
    fleet(monkeypatch, ["sw", "sp"])
    as_agent(monkeypatch, "sw")
    cli.main(["models"])
    out = capsys.readouterr().out
    assert "sw/sw-dev" in out and "sp/sp-dev" in out and "hidden" not in out
    monkeypatch.delenv("HERDR_ENV")
    cli.main(["models"])
    out = capsys.readouterr().out
    assert "[pool work]" in out and "[pool private]" in out and "hidden" not in out


def test_models_on_a_single_pool_install_is_unchanged(single, monkeypatch, capsys):
    fleet(monkeypatch, ["sa", "sb"])
    with pytest.raises(SystemExit) as e:        # no model in the config: the same problem as before
        cli.main(["models"])
    out = capsys.readouterr().out
    assert e.value.code == 1 and "[pool" not in out and "hidden" not in out
    assert out.splitlines()[0].startswith("sa/sa-dev") and out.splitlines()[1].startswith("sb/sb-dev")


# --- hk context --------------------------------------------------------------------------------------------------

def test_context_for_an_agent_shows_its_pool_only(multi, monkeypatch, capsys):
    fleet(monkeypatch, ["sw", "sp"])
    as_agent(monkeypatch, "sw")
    assert cli.main(["context", "--all"]) == 0
    out = capsys.readouterr().out
    assert "sw-dev" in out and "sp-dev" not in out and "1 agent(s);" in out
    assert out.splitlines()[-1] == "1 session of another pool hidden"
    assert cli.main(["context", "--all", "--json"]) == 0
    j = json.loads(capsys.readouterr().out)
    assert [r["agent"] for r in j["agents"]] == ["sw-dev"] and j["hidden"] == {"sessions": 1}
    assert cli.main(["context", "sp"]) == 0           # naming a hidden session shows nothing of it
    out = capsys.readouterr().out
    assert "sp-dev" not in out and "1 session of another pool hidden" in out


def test_context_for_a_human_groups_by_pool_and_an_agent_with_sees_sees_both(multi, widened, monkeypatch, capsys):
    fleet(monkeypatch, ["sw", "sp"])
    assert cli.main(["context", "--all"]) == 0
    out = capsys.readouterr().out
    assert out.index("[pool work]") < out.index("sw-dev") < out.index("[pool private]") < out.index("sp-dev")
    assert "hidden" not in out
    as_agent(monkeypatch, "sw")
    monkeypatch.setattr(cli, "load", lambda check_paths=False: widened)
    assert cli.main(["context", "--all"]) == 0
    out = capsys.readouterr().out
    assert "sw-dev" in out and "sp-dev" in out and "hidden" not in out and "[pool" not in out


def test_context_on_a_single_pool_install_is_unchanged(single, monkeypatch, capsys):
    fleet(monkeypatch, ["sa", "sb"])
    assert cli.main(["context", "--all"]) == 0
    out = capsys.readouterr().out
    assert "[pool" not in out and "hidden" not in out and "sa-dev" in out and "sb-dev" in out
    assert "2 agent(s);" in out
    assert cli.main(["context", "--all", "--json"]) == 0
    assert "hidden" not in json.loads(capsys.readouterr().out)


# --- hk usage ----------------------------------------------------------------------------------------------------

def test_usage_for_an_agent_shows_its_pool_only(multi, home, monkeypatch, capsys):
    monkeypatch.setattr(usage.time, "time", lambda: NOW)
    usage.record(INPUT, str(home / ".claude_w"), now=NOW - 30)
    usage.record(INPUT, str(home / ".claude_p"), now=NOW - 30)
    as_agent(monkeypatch, "sw")
    assert cli.main(["usage"]) == 0
    out = capsys.readouterr().out
    assert "claude_w" in out and "claude_p" not in out and " sp" not in out
    assert out.splitlines()[-1] == "1 session of another pool hidden"
    assert cli.main(["usage", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [r["profile"] for r in rows] == ["claude_w"]


def test_usage_probe_does_not_reach_another_pools_profile(multi, home, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    monkeypatch.setattr(usage, "probe", lambda cdir, **k: pytest.fail(f"probed {cdir}"))
    with pytest.raises(SystemExit) as e:
        cli.main(["usage", "--probe", "claude_p"])
    assert "not a profile of the config" in str(e.value)


def test_usage_for_a_human_groups_by_pool_and_with_sees_shows_both(multi, widened, home, monkeypatch, capsys):
    monkeypatch.setattr(usage.time, "time", lambda: NOW)
    assert cli.main(["usage"]) == 0
    out = capsys.readouterr().out
    assert out.index("[pool work]") < out.index("claude_w") < out.index("[pool private]") < out.index("claude_p")
    assert "hidden" not in out
    as_agent(monkeypatch, "sw")
    monkeypatch.setattr(cli, "load", lambda check_paths=False: widened)
    assert cli.main(["usage"]) == 0
    out = capsys.readouterr().out
    assert "claude_w" in out and "claude_p" in out and "hidden" not in out and "[pool" not in out


def test_usage_on_a_single_pool_install_is_unchanged(single, home, monkeypatch, capsys):
    monkeypatch.setattr(usage.time, "time", lambda: NOW)
    usage.record(INPUT, str(home / ".claude_a"), now=NOW - 30)
    want = ("profile       week  resets in    5h  measured  state  sessions\n"
            "claude_a       40%       1d0h   20% 0h00m ago  fresh  sa\n"
            "claude_b         -          -     -         -  none   sb\n")
    assert cli.main(["usage"]) == 0
    assert capsys.readouterr().out == want
    as_agent(monkeypatch, "ghost")
    assert cli.main(["usage"]) == 0
    assert capsys.readouterr().out == want


def test_usage_wrapper_path_is_untouched():
    src = open(usage.__file__).read()
    assert "pools_mod" not in src and "from . import" not in src and "import herdr_kit" not in src


# --- hk inbox list and hk inbox read --as ------------------------------------------------------------------------

def mail(session, agent, body, name="m1"):
    d = inbox.box(session, agent)
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}.json").write_text(json.dumps({"id": name, "from": "x/y", "to": f"{session}/{agent}", "body": body,
                                                "at": "2026-11-28T10:00:00+01:00"}))


def test_inbox_list_for_an_agent_shows_its_pool_only(multi, monkeypatch, capsys):
    mail("sw", "dev", "work secret")
    mail("sp", "dev", "private secret")
    as_agent(monkeypatch, "sw")
    assert cli.main(["inbox", "list"]) == 0
    out = capsys.readouterr().out
    assert "sw/dev" in out and "sp/dev" not in out and "secret" not in out
    assert out.splitlines()[-1] == "1 mailbox of another pool hidden"
    assert cli.main(["inbox", "list", "--json"]) == 0
    text = capsys.readouterr().out
    assert [r["mailbox"] for r in json.loads(text)] == ["sw/dev"] and "private" not in text


def test_inbox_list_for_an_agent_with_sees_and_for_a_human(multi, widened, monkeypatch, capsys):
    mail("sw", "dev", "work secret")
    mail("sp", "dev", "private secret")
    mail("stray", "dev", "no pool secret")
    assert cli.main(["inbox", "list"]) == 0
    out = capsys.readouterr().out
    assert out.index("[pool work]") < out.index("sw/dev") < out.index("[pool private]") < out.index("sp/dev") \
        < out.index("[no pool]") < out.index("stray/dev")
    assert "hidden" not in out and "secret" not in out          # a listing counts mailboxes, it never shows a body
    as_agent(monkeypatch, "sw")
    monkeypatch.setattr("herdr_kit.config.load", lambda **k: widened)
    assert cli.main(["inbox", "list"]) == 0
    out = capsys.readouterr().out
    assert "sw/dev" in out and "sp/dev" in out and "stray/dev" not in out
    assert out.splitlines()[-1] == "1 mailbox of another pool hidden"


def test_inbox_read_as_refuses_another_pools_mailbox_for_an_agent(multi, monkeypatch, capsys):
    mail("sp", "dev", "private secret")
    as_agent(monkeypatch, "sw")
    monkeypatch.setattr(inbox, "whoami", lambda timeout=30: ("sw", "dev"))
    with pytest.raises(SystemExit) as e:
        cli.main(["inbox", "read", "--as", "sp/dev"])
    out = capsys.readouterr()
    assert e.value.code == 3 and "pool work" in out.err and "private" not in out.err and "secret" not in out.out
    assert out.err.startswith("hk inbox read: ") and "hk inbox: hk inbox" not in out.err       # one prefix, not two
    assert len(inbox.pending("sp", "dev")) == 1                 # nothing was claimed
    with pytest.raises(SystemExit):
        cli.main(["inbox", "read", "--as", "sp/dev", "--peek"])
    assert "secret" not in capsys.readouterr().out


def test_inbox_read_as_stays_closed_even_when_the_pool_sees_the_other(widened, monkeypatch, capsys):
    mail("sp", "dev", "private secret")
    as_agent(monkeypatch, "sw")
    monkeypatch.setattr(inbox, "whoami", lambda timeout=30: ("sw", "dev"))
    with pytest.raises(SystemExit) as e:
        cli.main(["inbox", "read", "--as", "sp/dev"])
    assert e.value.code == 3 and "secret" not in capsys.readouterr().out      # `sees` widens names, not content


def test_inbox_read_as_a_mailbox_of_its_own_pool_and_a_human_reading_by_recipient(multi, monkeypatch, capsys):
    mail("sw", "lead", "same pool note")
    mail("sp", "dev", "private note")
    as_agent(monkeypatch, "sw")
    monkeypatch.setattr(inbox, "whoami", lambda timeout=30: ("sw", "dev"))
    assert cli.main(["inbox", "read", "--as", "sw/lead"]) == 0
    assert "same pool note" in capsys.readouterr().out
    monkeypatch.delenv("HERDR_ENV")
    monkeypatch.setattr(inbox, "whoami", lambda timeout=30: None)
    assert cli.main(["inbox", "read", "--as", "sp/dev"]) == 0               # a human reads per recipient
    assert "private note" in capsys.readouterr().out


def test_inbox_list_and_read_on_a_single_pool_install_are_unchanged(single, monkeypatch, capsys):
    mail("sa", "dev", "hello")
    mail("zz", "dev", "stray")
    assert cli.main(["inbox", "list"]) == 0
    human = capsys.readouterr().out
    assert human.splitlines()[0].startswith("sa/dev") and human.splitlines()[1].startswith("zz/dev")
    assert "hidden" not in human and "[pool" not in human
    as_agent(monkeypatch, "ghost")
    assert cli.main(["inbox", "list"]) == 0
    assert capsys.readouterr().out == human
    monkeypatch.setattr(inbox, "whoami", lambda timeout=30: ("ghost", "dev"))
    assert cli.main(["inbox", "read", "--as", "sa/dev"]) == 0
    assert "hello" in capsys.readouterr().out


def test_inbox_list_without_a_config_is_as_before(home, monkeypatch, capsys):
    mail("sx", "dev", "hello")
    as_agent(monkeypatch, "sx")
    assert cli.main(["inbox", "list"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("sx/dev") and "hidden" not in out


# --- hk usage --breakdown, --messages, --save-baseline and --rebaseline ------------------------------------------

def spend_transcripts(home, w=".claude_w", p=".claude_p"):
    """A week of calls in two config dirs: project wapp (woken by `wsender`) and project papp (`psender`)."""
    from test_spend import MSG, call, transcript, user
    for cdir, proj, who, n in ((w, "-Users-x-projects-wapp", "wsender", 1),
                               (p, "-Users-x-projects-papp", "psender", 2)):
        transcript(home / cdir / "projects" / proj / "s1.jsonl",
                   user(MSG.format(n=who, body="hi"), NOW - 3600),
                   call(f"m{n}", NOW - 3500, read=1_000_000 * n, out=1000))


@pytest.fixture
def spent(home, monkeypatch):
    spend_transcripts(home)
    monkeypatch.setattr(usage.time, "time", lambda: NOW)
    monkeypatch.setenv("HERDR_KIT_USAGE_DIR", str(home / "usage"))
    return home


@pytest.fixture
def spent_single(home, monkeypatch):
    spend_transcripts(home, ".claude_a", ".claude_b")
    monkeypatch.setattr(usage.time, "time", lambda: NOW)
    monkeypatch.setenv("HERDR_KIT_USAGE_DIR", str(home / "usage"))
    return home


def run_json(argv, capsys):
    assert cli.main(argv) == 0
    return json.loads(capsys.readouterr().out)


def test_breakdown_for_an_agent_scans_its_pool_only(multi, spent, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    j = run_json(["usage", "--breakdown", "--json"], capsys)
    assert j["calls"] == 1 and list(j["project"]) == ["wapp"] and list(j["profile"]) == ["claude_w"]
    assert j["hidden"] == {"sessions": 1} and "papp" not in json.dumps(j) and "claude_p" not in json.dumps(j)
    assert cli.main(["usage", "--breakdown"]) == 0
    out = capsys.readouterr().out
    assert "wapp" in out and "papp" not in out and "claude_p" not in out
    assert out.splitlines()[-1] == "1 session of another pool hidden"


def test_breakdown_for_a_human_and_for_an_agent_with_sees_covers_every_pool(multi, widened, spent, monkeypatch, capsys):
    j = run_json(["usage", "--breakdown", "--json"], capsys)
    assert j["calls"] == 2 and set(j["project"]) == {"wapp", "papp"} and "hidden" not in j
    as_agent(monkeypatch, "sw")
    monkeypatch.setattr(cli, "load", lambda check_paths=False: widened)
    j = run_json(["usage", "--breakdown", "--json"], capsys)
    assert j["calls"] == 2 and "hidden" not in j


def test_messages_for_an_agent_names_no_other_pools_sender_or_project(multi, spent, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    j = run_json(["usage", "--messages", "--json"], capsys)
    assert [(f["sender"], f["project"]) for f in j["flows"]] == [("wsender", "wapp")] and j["hidden"] == {"sessions": 1}
    assert cli.main(["usage", "--messages"]) == 0
    out = capsys.readouterr().out
    assert "wsender → wapp" in out and "psender" not in out and "papp" not in out
    assert out.splitlines()[-1] == "1 session of another pool hidden"
    monkeypatch.delenv("HERDR_ENV")
    j = run_json(["usage", "--messages", "--json"], capsys)
    assert {f["sender"] for f in j["flows"]} == {"wsender", "psender"} and "hidden" not in j


def test_an_agent_does_not_compare_its_slice_with_the_shared_baseline(multi, spent, monkeypatch, capsys):
    run_json(["usage", "--breakdown", "--json", "--save-baseline"], capsys)           # a human saves it
    assert run_json(["usage", "--breakdown", "--json"], capsys)["change_pct"] is not None
    as_agent(monkeypatch, "sw")
    assert run_json(["usage", "--breakdown", "--json"], capsys)["change_pct"] is None


@pytest.mark.parametrize("flag", ["--save-baseline", "--rebaseline"])
def test_an_agent_may_not_write_the_baseline_on_a_multi_pool_install(multi, spent, monkeypatch, capsys, flag):
    path = spent / "usage" / "baseline.json"
    as_agent(monkeypatch, "sw")
    argv = ["usage", flag] if flag == "--rebaseline" else ["usage", "--breakdown", flag]
    with pytest.raises(SystemExit) as e:
        cli.main(argv)
    out = capsys.readouterr()
    assert e.value.code == 3 and "hk usage" in out.err and "pool" in out.err and "only a human" in out.err
    assert not path.exists() and out.out == ""
    monkeypatch.setenv("HERDR_SESSION", "ghost")                   # a pane the config does not know: refused too
    with pytest.raises(SystemExit) as e:
        cli.main(argv)
    assert e.value.code == 3 and not path.exists()


def test_a_human_may_write_and_reprice_the_baseline_on_a_multi_pool_install(multi, spent, capsys):
    path = spent / "usage" / "baseline.json"
    assert run_json(["usage", "--breakdown", "--json", "--save-baseline"], capsys)["calls"] == 2
    assert path.exists()
    assert cli.main(["usage", "--rebaseline"]) == 0
    assert "re-priced" in capsys.readouterr().out


def test_an_agent_may_write_the_baseline_on_a_single_pool_install(single, spent_single, monkeypatch, capsys):
    as_agent(monkeypatch, "sa")
    assert run_json(["usage", "--breakdown", "--json", "--save-baseline"], capsys)["calls"] == 2
    assert (spent_single / "usage" / "baseline.json").exists()
    assert cli.main(["usage", "--rebaseline"]) == 0


def test_spend_dirs_leave_out_a_config_dir_a_hidden_session_shares(home, write_config):
    from herdr_kit import spend
    cfg = load(home, write_config, MULTI)
    assert spend.config_dirs(cfg, {"sw"}) == [str(home / ".claude_w")]
    assert spend.config_dirs(cfg, {"sw", "sp"}) == [str(home / ".claude_p"), str(home / ".claude_w")]
    import types                    # the config refuses one dir for two profiles, but this must not rest on that
    sess = lambda n, d: types.SimpleNamespace(name=n, env={"CLAUDE_CONFIG_DIR": d})     # noqa: E731
    shared = types.SimpleNamespace(sessions=[sess("sw", "/d/shared"), sess("sp", "/d/shared"), sess("sx", "/d/own")])
    assert spend.config_dirs(shared, {"sw", "sx"}) == ["/d/own"]       # its transcripts hold the hidden pool too


def test_usage_spend_views_on_a_single_pool_install_are_unchanged(single, spent_single, monkeypatch, capsys):
    outs = []
    for env in ({}, {"HERDR_ENV": "1", "HERDR_SESSION": "sa"}, {"HERDR_ENV": "1", "HERDR_SESSION": "ghost"}):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        got = []
        for argv in (["usage", "--breakdown"], ["usage", "--breakdown", "--json"], ["usage", "--messages"],
                     ["usage", "--messages", "--json"]):
            assert cli.main(argv) == 0
            got.append(capsys.readouterr().out)
        outs.append(got)
        for k in env:
            monkeypatch.delenv(k)
    assert outs[0] == outs[1] == outs[2]
    text, js, msgs, mjs = outs[0]
    assert text.startswith("last 7 days: 2 model calls") and "hidden" not in text and "[pool" not in text
    assert "hidden" not in json.loads(js) and "hidden" not in json.loads(mjs) and "hidden" not in msgs
    assert "wsender → wapp" in msgs and "psender → papp" in msgs


# --- minor cleanups ------------------------------------------------------------------------------------------------

def test_usage_rows_take_a_sessions_limit_without_losing_it(single):
    rows = usage.rows(single, NOW, sessions={"sb"})
    assert [(r["profile"], r["sessions"]) for r in rows] == [("claude_b", ["sb"])]


def test_inbox_list_with_no_mailboxes_says_so_on_a_multi_pool_install(multi, home, monkeypatch, capsys):
    assert cli.main(["inbox", "list"]) == 0
    assert capsys.readouterr().out.startswith("no mailboxes in ")
    as_agent(monkeypatch, "sw")
    mail("sp", "dev", "x")
    assert cli.main(["inbox", "list"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("no mailboxes in ") and out[-1] == "1 mailbox of another pool hidden"


# --- hk audit startup and hk spawn-policy outcomes ---------------------------------------------------------------

def test_project_pools_are_the_pools_of_the_sessions_that_run_it(multi):
    assert pools.project_pools(multi, multi.project("wapp")) == ["work"]
    assert pools.project_pools(multi, multi.project("papp")) == ["private"]


def audit_rows(capsys, argv=("audit", "startup", "--json")):
    assert cli.main(list(argv)) == 0
    return json.loads(capsys.readouterr().out)


def test_audit_startup_for_an_agent_names_its_pool_s_projects_only(multi, home, monkeypatch, capsys):
    from herdr_kit import audit
    seen = []
    monkeypatch.setattr(audit, "first_contexts", lambda dirs, since: seen.append([str(d) for d in dirs]) or {})
    as_agent(monkeypatch, "sw")
    rows = audit_rows(capsys)
    assert [r["project"] for r in rows] == ["wapp"] and seen == [[str(home / ".claude_w")]]
    assert cli.main(["audit", "startup"]) == 0
    out = capsys.readouterr().out
    assert "wapp" in out and "papp" not in out and out.splitlines()[-1] == "1 project of another pool hidden"


def test_audit_startup_for_a_human_and_an_agent_with_sees_covers_every_pool(multi, widened, home, monkeypatch, capsys):
    assert {r["project"] for r in audit_rows(capsys)} == {"wapp", "papp"}
    assert cli.main(["audit", "startup"]) == 0
    out = capsys.readouterr().out
    assert out.index("[pool work]") < out.index("wapp") < out.index("[pool private]") < out.index("papp")
    assert "hidden" not in out
    as_agent(monkeypatch, "sw")
    monkeypatch.setattr(cli, "load", lambda check_paths=False: widened)
    assert {r["project"] for r in audit_rows(capsys)} == {"wapp", "papp"}
    assert cli.main(["audit", "startup"]) == 0
    out = capsys.readouterr().out
    assert "hidden" not in out and "[pool" not in out


def audit_project(home):
    """The single-pool project `app` as a real folder: a CLAUDE.md, a MEMORY.md under the profile of `sa` and a skill,
    so every branch of the row text (CLAUDE.md, memory, sources) runs."""
    from herdr_kit import audit
    app = home / "app"
    app.mkdir()
    (app / "CLAUDE.md").write_text("one\ntwo\nthree\n")
    mem = home / ".claude_a" / "projects" / audit.slug(str(app.resolve())) / "memory"
    mem.mkdir(parents=True)
    (mem / "MEMORY.md").write_text("- a note\n" * 5)
    skill = home / ".claude_a" / "skills" / "tidy"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: tidy\ndescription: tidies things up\n---\nbody\n")
    (home / ".claude_a" / "settings.json").write_text("{}")


# the text `hk audit startup` printed for this folder at 4e35f19 (before the wall)
AUDIT_GOLDEN = ("app  first call no data  CLAUDE.md 3 lines / 0.0 KB (1 files, 0 outside)  rules unscoped 0  "
                "MEMORY 0.0 KB  MCP 0\n"
                "    sources ~tokens: CLAUDE.md 0k  rules 0k  MEMORY 0k  skills 0k (1)  agents 0k (0)  commands 0k (0)  rest n/a\n"
                "    largest plugins: user 0k\n")


def test_audit_startup_on_a_single_pool_install_is_unchanged(single, home, monkeypatch, capsys):
    audit_project(home)
    outs = []
    for env in ({}, {"HERDR_ENV": "1", "HERDR_SESSION": "sa"}, {"HERDR_ENV": "1", "HERDR_SESSION": "ghost"}):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        assert cli.main(["audit", "startup"]) == 0
        text = capsys.readouterr().out
        outs.append((text, audit_rows(capsys)))
        for k in env:
            monkeypatch.delenv(k)
    assert outs[0] == outs[1] == outs[2]
    text, rows = outs[0]
    assert text == AUDIT_GOLDEN
    assert [r["project"] for r in rows] == ["app"] and rows[0]["missing"] is False
    assert rows[0]["memory"]["profiles"] and rows[0]["source_counts"]["skills"] == 1


def test_audit_startup_names_nothing_to_a_pane_the_config_does_not_know(multi, home, monkeypatch, capsys):
    from herdr_kit import audit
    seen = []
    monkeypatch.setattr(audit, "first_contexts", lambda dirs, since: seen.append([str(d) for d in dirs]) or {})
    as_agent(monkeypatch, "ghost")
    assert audit_rows(capsys) == [] and seen == [[]]          # no dirs is "none", never "every dir"
    assert cli.main(["audit", "startup"]) == 0
    assert capsys.readouterr().out == "2 projects of another pool hidden\n" and seen == [[], []]


def spawn_runs(home):
    from test_spawnpolicy import run
    run(home / ".claude_w", "p1", "aw", type_="WorkType", texts=("done",))
    run(home / ".claude_p", "p2", "ap", type_="PrivType", texts=("done",))


@pytest.fixture
def spawned(home, monkeypatch):
    from test_spawnpolicy import T0
    from herdr_kit import spawnpolicy
    monkeypatch.setattr(spawnpolicy, "_now", lambda: T0 + spawnpolicy.timedelta(hours=1))
    spawn_runs(home)
    return home


def test_spawn_outcomes_for_an_agent_count_its_pool_s_runs_only(multi, spawned, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    j = run_json(["spawn-policy", "outcomes", "--json"], capsys)
    assert [g["type"] for g in j["groups"]] == ["WorkType"] and j["runs"] == 1 and j["hidden"] == {"sessions": 1}
    assert cli.main(["spawn-policy", "outcomes"]) == 0
    out = capsys.readouterr().out
    assert "WorkType" in out and "PrivType" not in out and out.splitlines()[-1] == "1 session of another pool hidden"


def test_spawn_outcomes_for_a_human_and_an_agent_with_sees_cover_every_pool(multi, widened, spawned, monkeypatch, capsys):
    j = run_json(["spawn-policy", "outcomes", "--json"], capsys)
    assert {g["type"] for g in j["groups"]} == {"WorkType", "PrivType"} and "hidden" not in j
    as_agent(monkeypatch, "sw")
    monkeypatch.setattr(cli, "load", lambda check_paths=False: widened)
    j = run_json(["spawn-policy", "outcomes", "--json"], capsys)
    assert {g["type"] for g in j["groups"]} == {"WorkType", "PrivType"} and "hidden" not in j


def test_spawn_outcomes_on_a_single_pool_install_are_unchanged(single, home, monkeypatch, capsys):
    from test_spawnpolicy import T0, run
    from herdr_kit import spawnpolicy
    monkeypatch.setattr(spawnpolicy, "_now", lambda: T0 + spawnpolicy.timedelta(hours=1))
    run(home / ".claude_a", "p1", "a1", type_="One", texts=("done",))
    run(home / ".claude_b", "p2", "a2", type_="Two", texts=("done",))
    outs = []
    for env in ({}, {"HERDR_ENV": "1", "HERDR_SESSION": "sa"}, {"HERDR_ENV": "1", "HERDR_SESSION": "ghost"}):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        assert cli.main(["spawn-policy", "outcomes"]) == 0
        text = capsys.readouterr().out
        outs.append((text, run_json(["spawn-policy", "outcomes", "--json"], capsys)))
        for k in env:
            monkeypatch.delenv(k)
    assert outs[0] == outs[1] == outs[2]
    assert "One" in outs[0][0] and "Two" in outs[0][0] and "hidden" not in outs[0][0] and "hidden" not in outs[0][1]
    assert outs[0][0].splitlines()[-1] == "2 subagent runs in the last 7 days, 2 without a spawn-log line"


def test_spawn_outcomes_count_nothing_for_a_pane_the_config_does_not_know(multi, spawned, monkeypatch, capsys):
    as_agent(monkeypatch, "ghost")
    j = run_json(["spawn-policy", "outcomes", "--json"], capsys)
    assert j["runs"] == 0 and j["groups"] == [] and j["hidden"] == {"sessions": 2}
    assert cli.main(["spawn-policy", "outcomes"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[-2] == "0 subagent runs in the last 7 days, 0 without a spawn-log line"
    assert out[-1] == "2 sessions of another pool hidden"


# --- final-review wave: priorities show, projects, bare compact ---------------------------------------------------

@pytest.fixture
def card_ran(monkeypatch):
    """`hk priorities show` finds a project with a card for any target; running its command is recorded (and fails)."""
    import dataclasses

    from herdr_kit import priorities
    ran = []

    def locate(cfg, session, agent, pane=None):
        proj = cfg.project({"sp": "papp", "sw": "wapp"}.get(session) or "app") or cfg.project("wapp")
        return dataclasses.replace(proj, priorities={"command": "echo", "timeout": 5})

    def run(proj, agent, roles, session):
        ran.append((proj.name, session, agent))
        raise RuntimeError("stub")
    monkeypatch.setattr(priorities, "_locate", locate)
    monkeypatch.setattr(priorities, "run_command", run)
    return ran


def test_priorities_show_refuses_another_pools_target_and_does_not_run_its_command(multi, card_ran, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    with pytest.raises(SystemExit) as e:
        cli.main(["priorities", "show", "sp/Sp-Dev"])
    assert e.value.code == 3 and card_ran == []
    err = capsys.readouterr().err
    assert "hk priorities show" in err and "pool private" in err and "pool work" in err
    # an unknown session of a multi-pool config fails closed too
    with pytest.raises(SystemExit) as e:
        cli.main(["priorities", "show", "ghost/x"])
    assert e.value.code == 3 and card_ran == []


def test_priorities_show_runs_for_the_same_pool_and_for_a_human(multi, widened, card_ran, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    with pytest.raises(SystemExit) as e:
        cli.main(["priorities", "show", "sw/Sw-Dev"])
    assert e.value.code == 1 and card_ran == [("wapp", "sw", "Sw-Dev")]          # the stub's failure, not a refusal
    monkeypatch.delenv("HERDR_ENV")
    monkeypatch.delenv("HERDR_SESSION")
    with pytest.raises(SystemExit) as e:
        cli.main(["priorities", "show", "sp/Sp-Dev"])
    assert e.value.code == 1 and card_ran[-1] == ("papp", "sp", "Sp-Dev")


def test_priorities_show_on_a_single_pool_install_is_unchanged(single, card_ran, monkeypatch, capsys):
    for env in ({}, {"HERDR_ENV": "1", "HERDR_SESSION": "sa"}, {"HERDR_ENV": "1", "HERDR_SESSION": "ghost"}):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        with pytest.raises(SystemExit) as e:
            cli.main(["priorities", "show", "sb/Dev"])
        assert e.value.code == 1
        for k in env:
            monkeypatch.delenv(k)
    assert len(card_ran) == 3


def test_projects_for_an_agent_shows_its_pool_only(multi, home, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    assert cli.main(["projects"]) == 0
    out = capsys.readouterr().out
    assert "wapp" in out and "papp" not in out and "sp-dev" not in out and ".claude_p" not in out
    assert out.splitlines()[-1] == "1 project of another pool hidden"
    assert cli.main(["projects", "--names"]) == 0
    assert capsys.readouterr().out == "wapp\n"                                  # no hidden line: it feeds completion


def test_projects_for_a_human_groups_by_pool(multi, home, capsys):
    assert cli.main(["projects"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "[pool work]" and out[1].startswith("wapp ") and out[2] == "[pool private]"
    assert out[3].startswith("papp ") and len(out) == 4
    assert cli.main(["projects", "--names"]) == 0
    assert capsys.readouterr().out == "wapp\npapp\n"


def test_projects_with_sees_shows_both_to_an_agent(home, write_config, monkeypatch, capsys):
    load(home, write_config, MULTI, sees='["private"]')
    as_agent(monkeypatch, "sw")
    assert cli.main(["projects"]) == 0
    out = capsys.readouterr().out
    assert "wapp" in out and "papp" in out and "hidden" not in out


def test_projects_on_a_single_pool_install_is_unchanged(single, home, monkeypatch, capsys):
    want = f"{'app':24} {'claude':8} agents: {'dev':30} ~/app\n"
    for env in ({}, {"HERDR_ENV": "1", "HERDR_SESSION": "sa"}, {"HERDR_ENV": "1", "HERDR_SESSION": "ghost"}):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        assert cli.main(["projects"]) == 0
        assert capsys.readouterr().out == want
        assert cli.main(["projects", "--names"]) == 0
        assert capsys.readouterr().out == "app\n"
        for k in env:
            monkeypatch.delenv(k)


def compact_line_setup(cfg, monkeypatch):
    from herdr_kit import compact
    state = {"sw/sw:p1": {"agent": "sw-dev", "last": {"at": 1, "action": "soft", "ctx_before": 1000}},
             "sp/sp:p1": {"agent": "sp-dev", "last": {"at": 2, "action": "hard", "ctx_before": 2000}, "failed": 1}}
    monkeypatch.setattr(compact, "read_state", lambda: state)
    monkeypatch.setattr(compact, "pid_alive", lambda: 1)
    monkeypatch.setattr(compact, "service_state", lambda: "running")
    monkeypatch.setattr(compact, "service_root", lambda: None)
    monkeypatch.setattr(cfg, "compact", {**cfg.compact, "enabled": True})
    monkeypatch.setattr(config, "load", lambda **k: cfg)


def test_bare_compact_names_no_agent_of_another_pool(multi, monkeypatch, capsys):
    compact_line_setup(multi, monkeypatch)
    as_agent(monkeypatch, "sw")
    assert cli.main(["compact"]) == 0
    out = capsys.readouterr().out
    assert "sw-dev" in out and "sp-dev" not in out and "alarm" not in out
    monkeypatch.delenv("HERDR_ENV")
    monkeypatch.delenv("HERDR_SESSION")
    assert cli.main(["compact"]) == 0
    out = capsys.readouterr().out
    assert "sp-dev" in out and "alarm" in out


def test_bare_compact_on_a_single_pool_install_is_unchanged(single, monkeypatch, capsys):
    from herdr_kit import compact
    state = {"sa/sa:p1": {"agent": "dev-a", "last": {"at": 1, "action": "soft", "ctx_before": 1000}},
             "sb/sb:p1": {"agent": "dev-b", "last": {"at": 2, "action": "hard", "ctx_before": 2000}}}
    monkeypatch.setattr(compact, "read_state", lambda: state)
    monkeypatch.setattr(compact, "pid_alive", lambda: 1)
    monkeypatch.setattr(compact, "service_state", lambda: "running")
    monkeypatch.setattr(compact, "service_root", lambda: None)
    monkeypatch.setattr(single, "compact", {**single.compact, "enabled": True})
    monkeypatch.setattr(config, "load", lambda **k: single)
    for env in ({}, {"HERDR_ENV": "1", "HERDR_SESSION": "sa"}):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        assert cli.main(["compact"]) == 0
        first = capsys.readouterr().out.splitlines()[0]
        assert first.endswith("last hard dev-b " + compact.datetime.fromtimestamp(2).strftime("%H:%M") + " 2k")
        for k in env:
            monkeypatch.delenv(k)


SHARED = '''
[[profile]]
name = "p"
pool = "private"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_p" }}
[[profile]]
name = "w"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_w" }}
[[session]]
name = "sp"
profile = "p"
projects = ["shared"]
[[session]]
name = "sw"
profile = "w"
projects = ["shared"]
[[project]]
name = "shared"
path = "{home}/shared"
agents = ["Dev"]
'''


def test_map_row_of_a_shared_project_names_only_visible_pools(home, write_config, monkeypatch):
    """A project run by sessions of two pools (a config doctor warns about): the row of an agent names its own pool, never
    the pool of the first session when that one is hidden."""
    cfg = load(home, write_config, SHARED)
    as_agent(monkeypatch, "sw")
    row = setup_map.build(cfg, who=pools.caller(cfg))["projects"][0]
    assert row["name"] == "shared" and row["sessions"] == ["sw"] and row["pool"] == "work"
    text = json.dumps(setup_map.build(cfg, who=pools.caller(cfg)))
    assert '"private"' not in text and ".claude_p" not in text and '"sp"' not in text
