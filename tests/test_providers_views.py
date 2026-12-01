# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT
# ruff: noqa: F811, E501  (fixtures are imported, then named as arguments; the tables are the output as printed)

"""hk usage, hk context and hk models with a non-Claude provider configured (v0.65.0): one row per (profile, provider)
in `hk usage`, a context row per Codex agent, a models row per Codex agent. The reads of the Codex adapter are
monkeypatched to fixed values here (the real ones are Task 11); nothing runs `codex` or reads `~/.codex`.

Without a configured non-Claude provider every view prints what it printed in 0.64.0 (`tests/test_pools_golden.py`)."""
import ast
import json
import sys
from pathlib import Path

import pytest
from test_pools_golden import CONFIG as GOLDEN_CONFIG
from test_pools_golden import GOLDEN, normalise, run, site  # noqa: F401

from herdr_kit import cli, config, herdr, providers, restart, usage
from herdr_kit.providers.base import Ctx, Detected

ROOT = Path(__file__).resolve().parents[1]
NOW = 1_800_000_000        # 2027-01-15T08:00:00Z

CONFIG = '''
[[profile]]
name = "w"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_w", CODEX_HOME = "{home}/.codex_w" }}
[[profile]]
name = "cx"
providers = ["codex"]
env = {{ CODEX_HOME = "{home}/.codex_cx" }}
[[session]]
name = "sw"
profile = "w"
projects = ["app"]
[[session]]
name = "scx"
profile = "cx"
projects = ["app"]
[[project]]
name = "app"
path = "{home}/app"
agents = ["Dev"]
'''

POOLS = '''
[[profile]]
name = "pa"
pool = "a"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_a", CODEX_HOME = "{home}/x/codex_a" }}
[[profile]]
name = "pb"
pool = "b"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_b", CODEX_HOME = "{home}/y/codex_a" }}
[[session]]
name = "sa"
profile = "pa"
projects = ["app"]
[[session]]
name = "sb"
profile = "pb"
projects = ["app"]
[[project]]
name = "app"
path = "{home}/app"
agents = ["Dev"]
'''

ALL = ("run", "usage", "context", "model")


def figure(pct, week_left=3 * 86400 + 5 * 3600, hours=10, at=NOW - 60):
    return {"profile": "x", "at": at, "seven_day_pct": pct, "seven_day_resets_at": str(NOW + week_left),
            "five_hour_pct": hours, "five_hour_resets_at": str(NOW + 600)}


def codex(monkeypatch, caps=ALL, figures=None, ctx=None, live=None):
    """The Codex adapter with the capabilities `caps` on and fixed reads: `figures(home)` the usage snapshot of a home,
    `ctx(sid)` a Ctx, `live(sid)` the live model. Returns the calls of each read."""
    cls = type(providers.get("codex"))
    calls = {"usage": [], "context": [], "live": []}

    def use(self, home, now, pool=None):
        calls["usage"].append((str(home), pool))
        return figures(str(home)) if figures else None

    def context(self, home, sid):
        calls["context"].append((str(home), sid))
        return ctx(sid) if ctx else None

    def live_model(self, home, sid):
        calls["live"].append((str(home), sid))
        return live(sid) if live else None
    monkeypatch.setattr(cls, "probe", lambda self, home: Detected(frozenset(caps), "ok", {}, ()))
    monkeypatch.setattr(cls, "usage", use)
    monkeypatch.setattr(cls, "context", context)
    monkeypatch.setattr(cls, "live_model", live_model)
    return calls


@pytest.fixture
def world(home, write_config, monkeypatch):
    monkeypatch.setattr(usage.time, "time", lambda: NOW)
    monkeypatch.chdir(home)
    write_config(CONFIG.format(home=home))
    return home


def cmd(argv, capsys):
    try:
        code = cli.main(argv)
    except SystemExit as e:
        code = e.code
    cap = capsys.readouterr()
    return code or 0, cap.out, cap.err


def agents(fake, *specs):
    """Herdr state: each spec (session, kind, name, sid) is a running agent of its session."""
    sessions = {}
    for n, (session, kind, name, sid) in enumerate(specs, 1):
        s = sessions.setdefault(session, {"running": True, "workspaces": [{"id": "w1", "label": "app", "tabs": [], "panes": []}],
                                          "agents": []})
        s["agents"].append({"agent": kind, "name": name, "pane_id": f"w1:p{n}", "agent_status": "idle", "workspace_id": "w1",
                            "agent_session": {"value": sid}})
    fake.set({"sessions": sessions})


# --- usage.py stays a script with the standard library only -----------------------------------------------------------

def module_level_imports(src):
    """(level, module) of every import that runs when the file is imported: nothing inside a function body."""
    out = []

    def walk(nodes):
        for node in nodes:
            if isinstance(node, ast.Import):
                out.extend((0, a.name) for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                out.append((node.level, node.module or ""))
            elif not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                walk(getattr(node, "body", []) + getattr(node, "orelse", []) + getattr(node, "finalbody", []))
    walk(ast.parse(src).body)
    return out


def test_usage_py_has_only_standard_library_imports_at_module_level():
    src = (ROOT / "lib" / "herdr_kit" / "usage.py").read_text()
    found = module_level_imports(src)
    assert found, "the walk found no import at all"
    assert [i for i in found if i[0] or i[1].split(".")[0] not in sys.stdlib_module_names] == []


def test_the_import_walk_sees_a_relative_import_and_ignores_a_function_body():
    """The control of the test above: the walk does catch what it guards, and only what runs at import."""
    src = "import json\nfrom . import providers\ndef f():\n    from . import views\nif True:\n    import herdr_kit\n"
    assert module_level_imports(src) == [(0, "json"), (1, ""), (0, "herdr_kit")]


# --- hk usage ----------------------------------------------------------------------------------------------------

def test_usage_is_byte_for_byte_without_a_configured_provider(site, capsys):
    for cmd_ in ("usage", "usage --json"):
        code, out, err = run(cmd_.split(), capsys)
        assert (code, normalise(cmd_, out, site), err) == (GOLDEN[cmd_][0], GOLDEN[cmd_][1], "")
        assert "provider" not in out
    # the control: the same install with a Codex home in a session's env has the column and the key on every row
    (site / ".config" / "herdr-kit" / "config.toml").write_text(
        GOLDEN_CONFIG.format(home=site).replace('{ CLAUDE_CONFIG_DIR = "' + str(site) + '/.claude_a" }',
                                                '{ CLAUDE_CONFIG_DIR = "' + str(site) + '/.claude_a", CODEX_HOME = "' + str(site) + '/.codex_a" }'))
    _, out, _ = run(["usage"], capsys)
    assert out.splitlines()[0].split()[:2] == ["profile", "provider"]
    _, out, _ = run(["usage", "--json"], capsys)
    rows = json.loads(out)
    assert [(r["profile"], r["provider"]) for r in rows] == [("claude_a", "claude"), ("claude_b", "claude"), ("claude_a", "codex")]


def test_a_codex_row_is_per_profile_and_provider_with_the_figure_of_the_adapter(world, monkeypatch, capsys):
    usage.write({"profile": "claude_w", "at": NOW - 30, "seven_day_pct": 70, "seven_day_resets_at": str(NOW + 86400),
                 "five_hour_pct": 5, "five_hour_resets_at": str(NOW + 100)})
    calls = codex(monkeypatch, figures=lambda h: figure(42) if h.endswith(".codex_w") else figure(8, week_left=7200, hours=0, at=NOW - 7200))
    code, out, err = cmd(["usage"], capsys)
    assert (code, err) == (0, "")
    assert out == """\
profile      provider  week  resets in    5h  measured  state  sessions
claude_w     claude     70%       1d0h    5% 0h00m ago  fresh  sw
w            codex      42%       3d5h   10% 0h01m ago  fresh  sw
cx           codex       8%      2h00m    0% 2h00m ago  fresh  scx
"""
    assert sorted(calls["usage"]) == sorted([(str(world / ".codex_w"), "default"), (str(world / ".codex_cx"), "default")])
    code, out, err = cmd(["usage", "--json"], capsys)
    rows = json.loads(out)
    assert [(r["profile"], r["provider"], r["sessions"], r["state"], r["seven_day_pct"], r["five_hour_pct"], r["at"]) for r in rows] == [
        ("claude_w", "claude", ["sw"], "fresh", 70, 5, NOW - 30),
        ("w", "codex", ["sw"], "fresh", 42, 10, NOW - 60),
        ("cx", "codex", ["scx"], "fresh", 8, 0, NOW - 7200)]
    assert rows[1]["seven_day_resets_at"] == str(NOW + 3 * 86400 + 5 * 3600)


@pytest.mark.parametrize("caps, figures", [(ALL, None), (("run",), lambda h: figure(42))])
def test_a_codex_row_with_no_figure_is_none_and_dashes(world, monkeypatch, capsys, caps, figures):
    """No figure from the adapter, and a capability that is off (its read is never made): the same dash row."""
    calls = codex(monkeypatch, caps=caps, figures=figures)
    _, out, _ = cmd(["usage"], capsys)
    assert out == """\
profile      provider  week  resets in    5h  measured  state  sessions
claude_w     claude       -          -     -         -  none   sw
w            codex        -          -     -         -  none   sw
cx           codex        -          -     -         -  none   scx
"""
    _, out, _ = cmd(["usage", "--json"], capsys)
    assert json.loads(out)[1:] == [
        {"profile": name, "provider": "codex", "sessions": [s], "state": "none", "seven_day_pct": None,
         "seven_day_resets_at": None, "five_hour_pct": None, "at": None} for name, s in (("w", "sw"), ("cx", "scx"))]
    assert bool(calls["usage"]) is ("usage" in caps)          # the control: the read is made exactly when the capability is on


def test_the_real_codex_adapter_has_no_reads_yet_so_its_rows_are_dashes(world, capsys):
    _, out, _ = cmd(["usage"], capsys)
    assert [ln.split()[:3] for ln in out.splitlines()[2:]] == [["w", "codex", "-"], ["cx", "codex", "-"]]


def test_a_codex_only_profile_has_no_claude_row(world, write_config, monkeypatch, capsys):
    codex(monkeypatch, figures=lambda h: figure(42))
    _, out, _ = cmd(["usage", "--json"], capsys)
    assert [(r["profile"], r["provider"]) for r in json.loads(out)] == [("claude_w", "claude"), ("w", "codex"), ("cx", "codex")]
    # the control: the same profile with no `providers` list and no config dir has the Claude row of ~/.claude
    write_config(CONFIG.format(home=world).replace('providers = ["codex"]\n', ""))
    _, out, _ = cmd(["usage", "--json"], capsys)
    assert ("claude", "claude") in [(r["profile"], r["provider"]) for r in json.loads(out)]


def test_probe_of_a_codex_row_says_there_is_no_probe(world, monkeypatch, capsys):
    probed = []
    monkeypatch.setattr(usage, "probe", lambda cdir, **kw: probed.append(cdir))
    codex(monkeypatch)
    for name in ("cx", "w"):
        with pytest.raises(SystemExit) as e:
            cli.main(["usage", "--probe", name])
        assert e.value.code == f"hk usage --probe: no probe for codex ({name})"
    with pytest.raises(SystemExit) as e:           # a name that is no profile at all keeps its own text
        cli.main(["usage", "--probe", "nobody"])
    assert e.value.code == "hk usage --probe: not a profile of the config: nobody"
    assert probed == []
    capsys.readouterr()
    cli.main(["usage", "--probe", "claude_w"])      # the control: a Claude profile is probed
    assert probed == [str(world / ".claude_w")]


def test_a_probe_name_is_not_a_codex_row_when_no_provider_is_configured(world, write_config, monkeypatch):
    write_config(CONFIG.format(home=world).replace(', CODEX_HOME = "' + str(world) + '/.codex_w"', "")
                 .replace('providers = ["codex"]\nenv = { CODEX_HOME = "' + str(world) + '/.codex_cx" }', f'env = {{ CLAUDE_CONFIG_DIR = "{world}/.claude_cx" }}'))
    assert not providers.configured(config.load(check_paths=False))
    with pytest.raises(SystemExit) as e:
        cli.main(["usage", "--probe", "cx"])
    assert e.value.code == "hk usage --probe: not a profile of the config: cx"


def test_rows_of_two_pools_with_a_home_of_one_name_stay_apart(home, write_config, monkeypatch, capsys):
    monkeypatch.setattr(usage.time, "time", lambda: NOW)
    monkeypatch.chdir(home)
    write_config(POOLS.format(home=home))
    calls = codex(monkeypatch, figures=lambda h: figure(11) if "/x/" in h else figure(66))
    _, out, _ = cmd(["usage", "--json"], capsys)
    rows = {(r["profile"], r["provider"]): r["seven_day_pct"] for r in json.loads(out)}
    assert rows[("pa", "codex")] == 11 and rows[("pb", "codex")] == 66
    assert sorted(calls["usage"]) == [(str(home / "x" / "codex_a"), "a"), (str(home / "y" / "codex_a"), "b")]
    _, out, _ = cmd(["usage"], capsys)
    assert "[pool a]\n" in out and "[pool b]\n" in out
    assert out.index("[pool a]") < out.index("pa ") < out.index("[pool b]") < out.index("pb ")


# --- hk context --------------------------------------------------------------------------------------------------

def test_context_row_for_codex_shows_tokens_window_and_dashes_for_cache(world, fake_herdr, monkeypatch, capsys):
    agents(fake_herdr, ("sw", "claude", "dev", "sid-dev"), ("scx", "codex", "cx", "sid-cx"))
    calls = codex(monkeypatch, ctx=lambda sid: Ctx(NOW - 30, 182_000, 258_000, None), live=lambda sid: "gpt-5-codex")
    code, out, err = cmd(["context"], capsys)
    assert (code, err) == (0, "")
    assert out == """\
SESSION  AGENT  PROJECT  STATE    CONTEXT  CACHE  EXPIRES  ASK NOW
scx      cx     app      idle   182k/258k  —            —        —
sw       dev    app      idle           —  —            —        —  no record

2 agent(s); asking all now ≈ $0.00
"""
    assert calls["context"] == [(str(world / ".codex_cx"), "sid-cx")] and calls["live"] == [(str(world / ".codex_cx"), "sid-cx")]
    _, out, _ = cmd(["context", "--json"], capsys)
    by = {r["agent"]: r for r in json.loads(out)["agents"]}
    cx = by["cx"]
    assert (cx["context_tokens"], cx["window_tokens"], cx["model"], cx["updated_at"], cx["cache"], cx["note"]) == (
        182_000, 258_000, "gpt-5-codex", "2027-01-15T07:59:30Z", None, "")
    assert "window_tokens" not in by["dev"]                        # a Claude row keeps its 0.64.0 keys


def test_context_row_without_the_capability_says_na(world, fake_herdr, monkeypatch, capsys):
    agents(fake_herdr, ("scx", "codex", "cx", "sid-cx"))
    calls = codex(monkeypatch, caps=("run",), ctx=lambda sid: Ctx(NOW, 1, 2, None), live=lambda sid: "m")
    _, out, _ = cmd(["context", "--all"], capsys)
    assert out == """\
SESSION  AGENT  PROJECT  STATE  CONTEXT  CACHE  EXPIRES  ASK NOW
scx      cx     app      idle         —  —            —        —  n/a (codex)

1 agent(s); asking all now ≈ $0.00
"""
    _, out, _ = cmd(["context", "--all", "--json"], capsys)
    cx = json.loads(out)["agents"][0]
    assert (cx["note"], cx["context_tokens"], cx["window_tokens"], cx["model"], cx["updated_at"]) == ("n/a (codex)", None, None, None, None)
    assert calls == {"usage": [], "context": [], "live": []}       # a capability that is off is never read


def test_the_compact_column_does_not_judge_a_codex_agent(world, write_config, fake_herdr, monkeypatch, capsys):
    """The daemon sizes Claude agents only: a huge Codex context gets no `hard` in COMPACT (the control: the same
    figure given to the column does)."""
    from herdr_kit import compact, context
    write_config('[compact]\nenabled = true\n' + CONFIG.format(home=world))
    agents(fake_herdr, ("scx", "codex", "cx", "sid-cx"))
    codex(monkeypatch, ctx=lambda sid: Ctx(NOW, 900_000, 1_000_000, None))
    cfg = config.load(check_paths=False)
    row = context.collect(cfg, cfg.sessions)[0]
    assert row["context_tokens"] == 900_000 and row["compact"] == "—"
    assert compact.column(cfg, row, {}) == "hard"      # the control: the column itself judges that figure, collect just does not ask it


def test_a_codex_agent_row_is_the_old_no_record_row_when_no_provider_is_configured(world, write_config, fake_herdr, monkeypatch, capsys):
    write_config('[[session]]\nname = "scx"\nprojects = ["app"]\n[[project]]\nname = "app"\npath = "~/app"\nagents = ["Dev"]\n')
    agents(fake_herdr, ("scx", "codex", "cx", "sid-cx"))
    calls = codex(monkeypatch, ctx=lambda sid: Ctx(NOW, 1, 2, None))
    _, out, _ = cmd(["context", "--json"], capsys)
    row = json.loads(out)["agents"][0]
    assert row["note"] == "no record" and "window_tokens" not in row and calls["context"] == []


# --- hk models ---------------------------------------------------------------------------------------------------

def claude_process(monkeypatch, model="opus"):
    monkeypatch.setattr(restart, "claude_process",
                        lambda s, pane, check=False: {"argv": ["claude", "--model", model, "--effort", "medium"], "pid": 7})


def test_models_lists_a_codex_agent_with_the_live_pair_and_never_fails(world, write_config, fake_herdr, monkeypatch, capsys):
    write_config('[defaults]\nmodel = "opus"\neffort = "medium"\n' + CONFIG.format(home=world))
    agents(fake_herdr, ("sw", "claude", "dev", "sid-dev"), ("scx", "codex", "cx", "sid-cx"))
    claude_process(monkeypatch)
    calls = codex(monkeypatch, live=lambda sid: "gpt-5-codex")
    code, out, err = cmd(["models"], capsys)
    assert (code, err) == (0, "")
    assert out == """\
sw/dev                    want opus medium  has opus medium
scx/cx                     want - -  has gpt-5-codex -  [codex]
"""
    assert calls["live"] == [(str(world / ".codex_cx"), "sid-cx")]


def test_models_row_of_a_codex_agent_without_a_live_model_is_dashes(world, write_config, fake_herdr, monkeypatch, capsys):
    agents(fake_herdr, ("scx", "codex", "cx", "sid-cx"))
    calls = codex(monkeypatch, caps=("run",), live=lambda sid: "never")
    code, out, _ = cmd(["models"], capsys)
    assert code == 0 and out == "scx/cx                     want - -  has - -  [codex]\n" and calls["live"] == []


def test_a_claude_problem_still_exits_1_beside_a_codex_row(world, write_config, fake_herdr, monkeypatch, capsys):
    """The control of 'never fails': the guard is still Claude's."""
    write_config('[defaults]\nmodel = "opus"\neffort = "medium"\n' + CONFIG.format(home=world))
    agents(fake_herdr, ("sw", "claude", "dev", "sid-dev"), ("scx", "codex", "cx", "sid-cx"))
    claude_process(monkeypatch, model="sonnet")
    codex(monkeypatch, live=lambda sid: "gpt-5-codex")
    code, out, _ = cmd(["models"], capsys)
    assert code == 1 and "sw/dev" in out and "scx/cx" in out
    assert [ln for ln in out.splitlines() if "!" in ln] == [out.splitlines()[0]]


def test_models_has_no_codex_row_when_no_provider_is_configured(world, write_config, fake_herdr, monkeypatch, capsys):
    write_config('[[session]]\nname = "scx"\nprojects = ["app"]\n[[project]]\nname = "app"\npath = "~/app"\nagents = ["Dev"]\n')
    agents(fake_herdr, ("scx", "codex", "cx", "sid-cx"))
    calls = codex(monkeypatch, live=lambda sid: "gpt-5-codex")
    code, out, _ = cmd(["models"], capsys)
    assert (code, out) == (0, "\n") and calls["live"] == []


# --- the pool wall -------------------------------------------------------------------------------------------------

def test_the_views_respect_the_pool_wall(home, write_config, fake_herdr, monkeypatch, capsys):
    monkeypatch.setattr(usage.time, "time", lambda: NOW)
    monkeypatch.chdir(home)
    write_config(POOLS.format(home=home))
    agents(fake_herdr, ("sa", "codex", "cxa", "sid-a"), ("sb", "codex", "cxb", "sid-b"))
    codex(monkeypatch, figures=lambda h: figure(11) if "/x/" in h else figure(66),
          ctx=lambda sid: Ctx(NOW, 100_000 if sid == "sid-a" else 200_000, 258_000, None), live=lambda sid: f"m-{sid}")
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", "sa")
    hidden = "1 session of another pool hidden"
    code, out, err = cmd(["usage"], capsys)
    assert (code, err) == (0, "") and "pa " in out and "pb " not in out and out.endswith(hidden + "\n")
    code, out, err = cmd(["usage", "--json"], capsys)
    assert [(r["profile"], r["provider"]) for r in json.loads(out)] == [("claude_a", "claude"), ("pa", "codex")]
    assert err == hidden + "\n"
    code, out, err = cmd(["models"], capsys)
    assert out == "sa/cxa                    want - -  has m-sid-a -  [codex]\n" + hidden + "\n"
    code, out, err = cmd(["context", "--all", "--json"], capsys)
    data = json.loads(out)
    assert [(r["agent"], r["context_tokens"]) for r in data["agents"]] == [("cxa", 100_000)] and data["hidden"] == {"sessions": 1}
    # the control: a human outside every pool sees both, grouped by pool
    monkeypatch.delenv("HERDR_ENV")
    monkeypatch.delenv("HERDR_SESSION")
    code, out, _ = cmd(["models"], capsys)
    assert "sa/cxa" in out and "sb/cxb" in out and "[pool a]" in out and "[pool b]" in out
    code, out, _ = cmd(["usage", "--json"], capsys)
    assert {(r["profile"], r["provider"]) for r in json.loads(out)} >= {("pa", "codex"), ("pb", "codex")}
    assert herdr.sessions()["sb"]["running"]
