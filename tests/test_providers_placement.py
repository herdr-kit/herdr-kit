# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT
# ruff: noqa: E501  (the expected texts are the output as printed)

"""Placement with a provider other than Claude (v0.65.0): the candidates are the profiles that accept the project's
kind, the ranking and the history are the project's provider's, a profile without Claude is never a candidate for a
Claude project, and a figure that cannot be probed is never probed.

The Codex reads are stubbed on the adapter class (the real ones are Task 11); nothing runs `codex` or reads `~/.codex`.
Without a configured non-Claude provider placement is what 0.64.0 did (`tests/test_placement_golden.py`)."""
import os

import pytest

from herdr_kit import config, herdr, placement, pools, providers, usage
from herdr_kit.providers.codex import CodexAdapter

NOW = 1_800_000_000
DAY = 86400
HOUR = 3600
SPARE = placement.SPARE_DROP

PROFILES = """\
[[profile]]
name = "a"
env = { CLAUDE_CONFIG_DIR = "~/.claude-a1", CODEX_HOME = "~/.codex_a" }

[[profile]]
name = "b"
env = { CLAUDE_CONFIG_DIR = "~/.claude-b1", CODEX_HOME = "~/.codex_b" }

"""
SESSIONS = """\
[[session]]
name = "sa"
profile = "a"

[[session]]
name = "sb"
profile = "b"

"""
# a profile that has Codex and no Claude, with a session of its own
CX = """\
[[profile]]
name = "cx"
providers = ["codex"]
env = { CODEX_HOME = "~/.codex_cx" }

[[session]]
name = "scx"
profile = "cx"

"""


def app(extra="", agent="codex"):
    return f'[[project]]\nname = "app"\npath = "~/code/app"\nagents = ["App"]\nagent = "{agent}"\n{extra}\n'


def world(write_config, text=PROFILES + SESSIONS, extra="", agent="codex"):
    write_config(text + app(extra, agent))
    cfg = config.load(check_paths=False)
    return cfg, cfg.project("app")


def snap(pct, age=60, resets_in=3 * DAY):
    return {"at": NOW - age, "seven_day_pct": pct, "seven_day_resets_at": str(NOW + resets_in)}


def ctx(**kw):
    base = dict(now=NOW, mode="act", caller="human", caller_session=None,
                states={"sa": True, "sb": True, "scx": True, "sp": True}, agents={}, snaps={}, history={})
    base.update(kw)
    return placement.Ctx(**base)


def rows(d):
    return {r["profile"]: r for r in d.candidates}


class Stub:
    """What the stubbed Codex adapter answers, by the folder name of the home it is asked about."""

    def __init__(self):
        self.figures, self.history, self.calls = {}, {}, []


@pytest.fixture
def codex(monkeypatch):
    stub = Stub()

    def usage_(self, home, now, pool=None):
        stub.calls.append(("usage", home.name, pool))
        return stub.figures.get(home.name)

    def history(self, home, project_path, now, days):
        stub.calls.append(("history", home.name, str(project_path), days))
        return stub.history.get(home.name)
    monkeypatch.setattr(CodexAdapter, "declared", frozenset({"run", "usage"}))
    monkeypatch.setattr(CodexAdapter, "usage", usage_)
    monkeypatch.setattr(CodexAdapter, "history", history)
    return stub


def fake_world(monkeypatch, states):
    monkeypatch.setattr(herdr, "session_states", lambda: states)
    monkeypatch.setattr(herdr, "result", lambda *a, **kw: {"agents": []})


def decided(cfg, p, **kw):
    c = placement.read_world(cfg, p, caller="human", caller_session=None, now=NOW, mode="act", **kw)
    return placement.decide(cfg, p, c)


# --- the ranking and the history are the project's provider's ---------------------------------------------------------

def test_a_codex_project_ranks_profiles_by_the_codex_figure(write_config, codex, monkeypatch):
    cfg, p = world(write_config)
    fake_world(monkeypatch, {"sa": True, "sb": True})
    monkeypatch.setattr(usage, "read", lambda name: pytest.fail("a Codex project reads no Claude figure"))
    codex.figures.update({".codex_a": snap(90), ".codex_b": snap(20)})
    d = decided(cfg, p)
    assert (d.rule, d.profile, d.session) == ("ranking", "b", "sb")
    assert {n: r["estimate"] for n, r in rows(d).items()} == {"a": 90, "b": 20}
    assert ("usage", ".codex_b", "default") in codex.calls        # the adapter is asked with the profile's home and pool
    codex.figures.update({".codex_a": snap(10), ".codex_b": snap(92)})
    assert decided(cfg, p).profile == "a"                           # and it is the figure that decides


def test_the_registry_gives_a_codex_project_an_entry_only_when_its_adapter_reads(write_config, codex, monkeypatch):
    assert set(placement.PROVIDERS) == {"claude", "codex"} and "none" not in placement.PROVIDERS
    assert "gemini" not in placement.PROVIDERS and "gemini" not in placement.PROVIDERS.keys()
    monkeypatch.setattr(CodexAdapter, "declared", frozenset({"run"}))        # a history read alone is enough
    assert "codex" in placement.PROVIDERS
    monkeypatch.undo()                                                      # the adapter of this release: it only runs
    assert set(placement.PROVIDERS) == {"claude"}
    monkeypatch.setattr(CodexAdapter, "declared", frozenset({"run", "usage"}))   # a usage figure alone is enough
    assert set(placement.PROVIDERS) == {"claude", "codex"}


def test_a_codex_project_without_a_figure_takes_the_default_rule(write_config, codex, monkeypatch):
    cfg, p = world(write_config)
    fake_world(monkeypatch, {"sa": True, "sb": True})
    d = decided(cfg, p)                                              # the adapter answers None for both homes
    assert (d.rule, d.profile, d.session) == ("default", "a", "sa")
    assert [r["state"] for r in d.candidates] == ["none", "none"]
    assert "no figure" in placement.text(d, "act", NOW)


def test_a_codex_project_without_a_reading_adapter_takes_the_default_rule(write_config, home, monkeypatch):
    cfg, p = world(write_config)                                     # no stub: the Codex adapter of this release only runs
    fake_world(monkeypatch, {"sa": True, "sb": True})
    assert "codex" not in placement.PROVIDERS
    d = decided(cfg, p)
    assert (d.rule, d.session) == ("default", "sa") and not os.path.exists(home / ".codex_a")


def test_history_is_the_adapters(write_config, codex, monkeypatch):
    cfg, p = world(write_config)
    fake_world(monkeypatch, {"sa": True, "sb": True})
    codex.figures.update({".codex_a": snap(90), ".codex_b": snap(20)})
    codex.history.update({".codex_a": NOW - 10, ".codex_b": NOW - 50})
    d = decided(cfg, p)
    assert (d.rule, d.profile) == ("history", "a")                   # the newest mtime of the stub history, not the ranking
    assert ("history", ".codex_a", os.path.expanduser(p.path), cfg.placement["history_days"]) in [
        (c[0], c[1], os.path.expanduser(c[2]), c[3]) for c in codex.calls if c[0] == "history"]
    codex.history.update({".codex_a": None, ".codex_b": None})
    assert decided(cfg, p).rule == "ranking"                         # positive control: without it the ranking decides


def test_a_pin_and_a_flag_still_beat_the_ranking_for_codex(write_config, codex, monkeypatch):
    cfg, p = world(write_config, extra='profile = "a"')
    fake_world(monkeypatch, {"sa": True, "sb": True})
    codex.figures.update({".codex_a": snap(90), ".codex_b": snap(20)})
    d = decided(cfg, p)
    assert (d.rule, d.profile) == ("pin", "a")
    assert placement.decide(cfg, p, placement.read_world(
        cfg, p, caller="human", caller_session=None, now=NOW, mode="act", profile="b")).rule == "profile"
    assert placement.decide(cfg, p, placement.read_world(
        cfg, p, caller="human", caller_session=None, now=NOW, mode="act", session="sb")).rule == "session"
    cfg, p = world(write_config)                                     # positive control: with no pin the ranking wins
    assert decided(cfg, p).rule == "ranking"


# --- the filter by the profile's providers ----------------------------------------------------------------------------------

def test_a_codex_only_profile_is_no_candidate_for_a_claude_project(write_config, home, monkeypatch):
    cfg, p = world(write_config, PROFILES + SESSIONS + CX, agent="claude")
    prof = cfg.profile("cx")
    assert not prof.has_claude
    fake_world(monkeypatch, {"sa": True, "sb": True, "scx": True})
    read = []
    monkeypatch.setattr(usage, "read", lambda name: read.append(name) or None)
    # the Claude config dir a Codex-only profile would have by default holds the newest conversation of the project
    enc = placement._encoded(os.path.expanduser(p.path).rstrip("/"))
    t = home / ".claude" / "projects" / enc / "s.jsonl"
    t.parent.mkdir(parents=True)
    t.write_text("{}\n")
    os.utime(t, (NOW - 5, NOW - 5))
    c = placement.read_world(cfg, p, caller="human", caller_session=None, now=NOW, mode="act")
    assert c.history.get("cx") is None and c.snaps.get("cx") is None
    assert usage.profile(prof.cdir) not in read                      # no `~/.claude` figure was asked for
    c.snaps = {"a": snap(90), "b": snap(90), "cx": snap(1)}          # it would win the ranking if it were a candidate
    d = placement.decide(cfg, p, c)
    assert (d.rule, d.profile) == ("ranking", "a")
    assert rows(d)["cx"]["dropped"] == "profile cx lists providers [codex]; add \"claude\" to its providers in [[profile]] cx"
    assert rows(d)["cx"]["sessions"] == [] and rows(d)["a"]["dropped"] is None
    c.history["cx"] = NOW - 1                                        # and it does not win by history either
    assert placement.decide(cfg, p, c).rule == "ranking"
    # positive control: a profile of the same default dir that has Claude counts its conversation
    cfg2, p2 = world(write_config, '[[profile]]\nname = "c2"\n[[session]]\nname = "s2"\nprofile = "c2"\n'
                     '[[session]]\nname = "s3"\nprofile = "c2"\n', agent="claude")
    c2 = placement.read_world(cfg2, p2, caller="human", caller_session=None, now=NOW, mode="act")
    assert c2.history["c2"] == NOW - 5


def test_a_profile_without_claude_that_lists_nothing_is_still_no_candidate_for_a_claude_project(write_config, monkeypatch):
    cfg, p = world(write_config, PROFILES + SESSIONS + CX, agent="claude")
    from dataclasses import replace
    cfg.profiles[:] = [replace(x, providers=None, kinds=("codex",)) if x.name == "cx" else x for x in cfg.profiles]
    d = placement.decide(cfg, p, ctx(snaps={"a": snap(90), "b": snap(90), "cx": snap(1)}))
    assert d.profile == "a" and rows(d)["cx"]["dropped"] == "profile cx has no Claude"


def test_a_profile_without_a_providers_list_stays_a_candidate_for_every_kind(write_config, codex, monkeypatch):
    plain = '[[profile]]\nname = "plain"\n[[session]]\nname = "sp"\nprofile = "plain"\n'
    cfg, p = world(write_config, PROFILES + SESSIONS + plain)
    assert cfg.profile("plain").providers is None and "codex" not in cfg.profile("plain").kinds
    c = ctx(snaps={"a": snap(90), "b": snap(90), "plain": snap(5)})
    d = placement.decide(cfg, p, c)
    assert (d.rule, d.profile) == ("ranking", "plain") and rows(d)["plain"]["dropped"] is None
    for kind in ("claude", "gemini"):                                # every kind, not only codex
        cfg, p = world(write_config, PROFILES + SESSIONS + plain, agent=kind)
        assert placement.decide(cfg, p, ctx(snaps={"a": snap(90), "b": snap(90), "plain": snap(5)})).profile == (
            "plain" if kind == "claude" else "a")
    fake_world(monkeypatch, {"sa": True, "sb": True, "sp": True})
    cfg, p = world(write_config, PROFILES + SESSIONS + plain)
    codex.figures[".codex"] = snap(1)                                # what the default Codex home would say, if it were read
    codex.history[".codex"] = NOW - 1
    c = placement.read_world(cfg, p, caller="human", caller_session=None, now=NOW)
    assert c.snaps["plain"] is None and c.history["plain"] is None   # a profile with no Codex home has no Codex figure
    assert not [x for x in codex.calls if x[1] == ".codex"]
    cfg, p = world(write_config, PROFILES + SESSIONS + plain.replace('name = "plain"', 'name = "plain"\nenv = { CODEX_HOME = "~/.codex" }'))
    c = placement.read_world(cfg, p, caller="human", caller_session=None, now=NOW)       # positive control: with the variable it is read
    assert c.snaps["plain"]["seven_day_pct"] == 1 and c.history["plain"] == NOW - 1


def test_an_explicit_list_without_the_kind_drops_the_profile_with_its_reason(write_config, codex, monkeypatch):
    only = PROFILES + SESSIONS + '[[profile]]\nname = "w"\nproviders = ["claude"]\n[[session]]\nname = "sw"\nprofile = "w"\n'
    cfg, p = world(write_config, only)
    fake_world(monkeypatch, {"sa": True, "sb": True, "sw": True})
    codex.figures.update({".codex_a": snap(90), ".codex_b": snap(60)})
    c = placement.read_world(cfg, p, caller="human", caller_session=None, now=NOW, mode="act")
    assert not [x for x in codex.calls if x[1] == ".codex"]          # no figure read for a profile that does not accept it
    c.snaps["w"] = snap(1)                                           # it would win if it were a candidate
    d = placement.decide(cfg, p, c)
    reason = 'profile w lists providers [claude]; add "codex" to its providers in [[profile]] w'
    assert (d.rule, d.profile) == ("ranking", "b") and rows(d)["w"]["dropped"] == reason
    assert placement.text(d, "act", NOW).count("w: 1% fresh") == 1 and f"(dropped: {reason})" in placement.text(d, "act", NOW)
    flag = placement.decide(cfg, p, placement.read_world(cfg, p, caller="human", caller_session=None, now=NOW,
                                                         mode="act", profile="w"))
    assert flag.refusal.code == "not_accepted" and flag.refusal.text == reason     # a flag naming it is refused, with the reason
    cfg, p = world(write_config, only, extra='profile = "w"')
    c = ctx(snaps={"a": snap(90), "b": snap(60), "w": snap(1)})
    d = placement.decide(cfg, p, c)                                   # a pin to it is skipped, with the reason
    assert (d.rule, d.profile) == ("ranking", "b") and d.note == f"pin w skipped: {reason}"
    only_claude_last = only.replace('providers = ["claude"]', 'providers = ["claude", "codex"]')
    cfg, p = world(write_config, only_claude_last)                    # positive control: listing the kind makes it a candidate
    placement.read_world(cfg, p, caller="human", caller_session=None, now=NOW, mode="act")
    assert ("usage", ".codex", "default") in codex.calls and codex.calls.count(("usage", ".codex", "default")) == 1
    d = placement.decide(cfg, p, ctx(snaps={"a": snap(90), "b": snap(93), "w": snap(1)}))
    assert (d.rule, d.profile) == ("ranking", "w") and rows(d)["w"]["dropped"] is None


def test_the_provider_filter_runs_after_the_pool_filter(write_config, codex, monkeypatch):
    other = ('[[profile]]\nname = "o"\npool = "private"\nproviders = ["codex"]\nenv = { CODEX_HOME = "~/.codex_o" }\n'
             '[[session]]\nname = "so"\nprofile = "o"\n')
    cfg, p = world(write_config, PROFILES + SESSIONS + other, extra='pool = "default"')
    fake_world(monkeypatch, {"sa": True, "sb": True, "so": True})
    codex.figures.update({".codex_a": snap(90), ".codex_b": snap(60), ".codex_o": snap(1)})
    d = decided(cfg, p)
    assert pools.pool_of(cfg, "so") == "private" and (d.pool, d.rule, d.profile) == ("default", "ranking", "b")
    assert set(rows(d)) == {"a", "b"}                                 # the other pool's profile is no row at all
    assert not [c for c in codex.calls if c[1] == ".codex_o"]         # and no figure of it was read
    cfg, p = world(write_config, PROFILES + SESSIONS + other.replace('pool = "private"\n', ""),
                   extra='pool = "default"')              # positive control: in the pool it is a candidate
    codex.figures[".codex_b"] = snap(93)
    d = decided(cfg, p)
    assert (d.profile, set(rows(d))) == ("o", {"a", "b", "o"})


def test_a_profile_without_claude_is_read_for_neither_figure_nor_history(write_config, home, monkeypatch):
    cfg, p = world(write_config, PROFILES + SESSIONS + CX, agent="claude")
    enc = placement._encoded(os.path.expanduser(p.path).rstrip("/"))
    t = home / ".claude" / "projects" / enc / "s.jsonl"
    t.parent.mkdir(parents=True)
    t.write_text("{}\n")
    os.utime(t, (NOW - 5, NOW - 5))
    read = []
    monkeypatch.setattr(usage, "read", lambda name: read.append(name) or snap(1))
    cx = cfg.profile("cx")
    assert placement.claude_figure(cx) is None and placement.claude_history(cx, p, NOW, 30) is None and read == []
    assert placement.has_figure(cx) is False
    from dataclasses import replace
    has = replace(cx, providers=None, kinds=("claude", "codex"))     # positive control: the same dir of a profile with Claude
    assert placement.claude_figure(has) == snap(1) and read == [usage.profile(has.cdir)]
    assert placement.claude_history(has, p, NOW, 30) == NOW - 5


# --- the probe ---------------------------------------------------------------------------------------------------------------

def test_no_probe_is_asked_for_a_provider_that_cannot_probe(write_config, codex):
    cfg, p = world(write_config)
    boom = []

    def probe(cdir, timeout):
        boom.append(cdir)
        return snap(10)
    stale = {"a": snap(20, age=7 * HOUR), "b": snap(93)}
    c = ctx(snaps=dict(stale))
    d = placement.place(cfg, p, c, probe=probe)
    assert (d.rule, d.profile, d.probe) == ("ranking", "a", []) and boom == [] and c.snaps["a"] == stale["a"]
    c = ctx(snaps={"a": None, "b": snap(93)})                         # no figure at all on the winner: still no probe
    assert placement.place(cfg, p, c, probe=probe).probe == [] and boom == []
    # positive control: a Claude project with the same stale figure on its winner is probed
    cfg, p = world(write_config, agent="claude")
    c = ctx(snaps=dict(stale))
    d = placement.place(cfg, p, c, probe=probe)
    assert boom == [cfg.profile("a").cdir] and c.snaps["a"] == snap(10) and d.probe == []


def test_show_probe_never_asks_for_a_profile_without_claude_nor_for_a_provider_that_cannot_probe(write_config, codex, monkeypatch):
    text = PROFILES + SESSIONS + CX
    who = pools.Caller("human", None, None)
    asked = []

    def probe(cdir, timeout):
        asked.append(os.path.basename(cdir))
        return None
    fake_world(monkeypatch, {"sa": True, "sb": True, "scx": True})
    cfg, p = world(write_config, text, agent="claude")
    placement.show_rows(cfg, who, [], True, probe, NOW)
    assert sorted(asked) == [".claude-a1", ".claude-b1"]               # the Codex-only profile has no Claude dir to ask
    asked.clear()
    cfg, p = world(write_config, text)                                # a Codex project: nothing to probe
    placement.show_rows(cfg, who, [], True, probe, NOW)
    assert asked == []


# --- what the rows say -------------------------------------------------------------------------------------------------------

def test_the_row_names_the_provider_of_the_figure_only_when_configured(write_config, codex, monkeypatch):
    cfg, p = world(write_config)
    codex.figures.update({".codex_a": snap(90), ".codex_b": snap(20)})
    c = ctx(snaps={"a": snap(90), "b": snap(20)})
    d = placement.decide(cfg, p, c)
    assert providers.configured(cfg) and d.figure == "codex"
    assert "(profile b, ranking (codex figure); candidates:" in placement.text(d, "act", NOW)
    fake_world(monkeypatch, {"sa": True, "sb": True})
    row = placement.show_rows(cfg, pools.Caller("human", None, None), ["app"], False, None, NOW)[0][0]
    assert row["figure"] == "codex" and "(profile" in placement.show_text(row, NOW)
    assert "ranking (codex figure)" in placement.show_text(row, NOW)
    # a rule that is no ranking does not name it
    cfg_pin, p_pin = world(write_config, extra='profile = "a"')
    d_pin = placement.decide(cfg_pin, p_pin, c)
    assert d_pin.rule == "pin" and d_pin.figure is None and " figure)" not in placement.text(d_pin, "act", NOW)
    # without a configured non-Claude provider: what 0.64.0 wrote, and no new key
    plain = '[[profile]]\nname = "a"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-a1" }\n[[profile]]\nname = "b"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-b1" }\n'
    cfg, p = world(write_config, plain + SESSIONS, agent="claude")
    assert not providers.configured(cfg)
    d = placement.decide(cfg, p, c)
    assert d.rule == "ranking" and "(profile b, ranking; candidates:" in placement.text(d, "act", NOW) and " figure)" not in placement.text(d, "act", NOW)
    row = placement.show_rows(cfg, pools.Caller("human", None, None), ["app"], False, None, NOW)[0][0]
    assert "figure" not in row and " figure)" not in placement.show_text(row, NOW)
    # configured, a Claude project: the provider is Claude's
    cfg, p = world(write_config, agent="claude")
    assert "ranking (claude figure)" in placement.text(placement.decide(cfg, p, c), "act", NOW)
