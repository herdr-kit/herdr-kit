# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`migrate.move`, the part of the run after the exits: what is copied between two Claude profiles and what is not,
folder trust, the same-profile rules (nothing copied, the conversation resumed in place, the probe gate, the
read-back of `agent_session`), and a claude process that outlives its `/exit`.

The world is `tests/test_migrate_plan.py`'s: `s1` and `s4` run profile `pa` (`~/.claude-one`), `s2` runs profile `pb`
(`~/.claude-two`). The in-memory Herdr ends an agent on `/exit` and keeps its record and its pane's `agent_session`
unless a test says otherwise; no test raises a notification or runs a real `ps`."""
import json
import os
import re
from types import SimpleNamespace

import pytest
from test_migrate_plan import CONFIG, W
from test_migrate_run import plan_of, typed

from herdr_kit import compact, config, handoff, handoff_progress, herdr, migrate, migrate_ledger

NOT = {"survives_exit": False, "clear": None, "trigger": "exit"}
CLEARS = {"survives_exit": True, "clear": ["pane", "forget", "{pane}"], "trigger": "attach"}
STUCK = {"survives_exit": True, "clear": None, "trigger": "attach"}
RESUME = "herdr-kit handoff: this agent was moved from session s1 to {to}; this is the same conversation"
NEW = "herdr-kit handoff: this agent moved from session s1 to {to} and starts a new conversation on purpose"
LOST = "herdr-kit handoff: this agent moved from session s1 to {to} and starts without its earlier conversation"
OUTLIVED = "claude still running in its pane after /exit"


@pytest.fixture(autouse=True)
def no_other_runner(monkeypatch):
    monkeypatch.setattr(migrate, "other_runs", lambda pid: [])


@pytest.fixture(autouse=True)
def at_the_seam(monkeypatch):
    """These tests are about the run up to the point where the agents would be started in <to>: the start itself (the
    handoff's `start_in`) is replaced, so the marker and the ledger are as the run leaves them there. The whole run is
    in `tests/test_migrate_finish.py`."""
    monkeypatch.setattr(handoff, "start_in", lambda cfg, p, dst, wound, moved, report: True)


@pytest.fixture
def w(home, write_config, monkeypatch):
    return W(home, write_config, monkeypatch)


@pytest.fixture
def seen(monkeypatch):
    """What `migrate.move` was given and returned (the report dict is the run's own, mutated in place)."""
    calls = []
    real = migrate.move

    def spy(cfg, p, src, dst, go, wound, report):
        out = real(cfg, p, src, dst, go, wound, report)
        calls.append(SimpleNamespace(go=[a["agent"] for a in go], wound=wound, report=report, moved=out))
        return out
    monkeypatch.setattr(migrate, "move", spy)
    return calls


def cfg_of():
    return config.load(check_paths=False)


def one_profile(w, probe=NOT, survives=False):
    """s4 runs and shares s1's profile; the probe says `probe`; the pane keeps its record after /exit when `survives`."""
    w.fake.sessions["s4"]["running"] = True
    w.monkeypatch.setattr(migrate, "PROBE", probe)
    w.fake.session_survives_exit = survives


def put(root, rel, text):
    f = root / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    return f


def tree(root):
    """{relative path: bytes} of every file under `root`."""
    return {str(f.relative_to(root)): f.read_bytes() for f in sorted(root.rglob("*"))
            if f.is_file() and ".claude.json" not in f.name}            # the profile's `.claude.json` is the trust tests'


def migrate_to(w, names=("api", "web"), dst="s2", **kw):
    p = plan_of(w, names, dst=dst, **kw)
    return migrate.run(cfg_of(), p), p


def marker(to):
    return handoff_progress.load(to)


def rows_of():
    return [json.loads(x) for x in compact.log_path().read_text().splitlines()]


# --- copy_conversation onto itself ------------------------------------------------------------------------------

def conversation(root, sid="sid-x"):
    put(root, f"projects/-api/{sid}.jsonl", "line\n")
    put(root, f"projects/-api/{sid}/sub.txt", "sub")
    put(root, f"file-history/{sid}/h1", "h")
    put(root, f"tasks/{sid}/t1", "t")
    return [f"projects/-api/{sid}.jsonl", f"projects/-api/{sid}", f"file-history/{sid}", f"tasks/{sid}"]


@pytest.mark.parametrize("how", ["same folder", "a symlink to it", "it as the symlink"])
def test_copy_conversation_onto_itself_changes_nothing_and_returns_the_paths(tmp_path, how):
    src = tmp_path / "claude"
    paths = conversation(src)
    link = tmp_path / "link"
    link.symlink_to(src)
    a, b = {"same folder": (src, src), "a symlink to it": (src, link), "it as the symlink": (link, src)}[how]
    before, ino = tree(src), os.stat(src / paths[0]).st_ino
    assert handoff.copy_conversation(a, b, "sid-x", "T") == paths
    assert tree(src) == before and os.stat(src / paths[0]).st_ino == ino
    assert not [f for f in src.rglob("*") if ".bak-" in f.name]


def test_copy_conversation_between_two_folders_copies_and_keeps_the_source(tmp_path):
    """The positive control of the test above: another folder gets the files and the old ones are renamed."""
    src, dst = tmp_path / "one", tmp_path / "two"
    paths = conversation(src)
    put(dst, paths[0], "older")
    before = tree(src)
    assert handoff.copy_conversation(src, dst, "sid-x", "T") == paths
    assert tree(src) == before
    assert (dst / paths[0]).read_text() == "line\n" and (dst / f"{paths[0]}.bak-T").read_text() == "older"
    assert (dst / paths[1] / "sub.txt").read_text() == "sub" and (dst / paths[3] / "t1").read_text() == "t"


def test_copy_conversation_onto_itself_without_a_transcript_is_none(tmp_path):
    src = tmp_path / "claude"
    put(src, "projects/-api/other.jsonl", "x")
    assert handoff.copy_conversation(src, src, "sid-x", "T") is None
    assert handoff.copy_conversation(src, src, "", "T") is None


# --- one profile: nothing copied, resumed in place -------------------------------------------------------------

def test_same_profile_migration_copies_nothing_and_resumes_with_the_sid(w, seen):
    one_profile(w)
    c1 = w.c1
    paths = conversation(c1, "sid-api")
    profile = put(c1, ".claude.json", json.dumps({"projects": {"/other": {"hasTrustDialogAccepted": True}}}))
    before, profile_bytes = tree(c1), profile.read_bytes()
    ok, p = migrate_to(w, ("api",), dst="s4")
    cfg = cfg_of()
    assert cfg.handoff["conversation"] == "fresh" and ok is True and seen[0].go == ["api"]
    assert tree(c1) == before                                           # no .bak, nothing copied
    assert profile.read_bytes() == profile_bytes and list(c1.glob(".claude.json.*")) == []     # no trust write
    assert w.fake.by_pane("s1", w.pane("api"))["name"] is None and w.fake.by_pane("s1", w.pane("web"))["name"] == "web"
    m = marker("s4")
    assert m["moved"]["api"] == paths
    assert m["wound"]["api"]["resume"] is True and m["wound"]["api"]["fresh_ok"] is True
    assert handoff.continues(cfg, "api", m["wound"], m["moved"]) is True
    text, _ = handoff.resume_prompt(cfg, p, p["move"][0], m["wound"], m["moved"], tail=False)
    assert text.startswith(RESUME.format(to="s4")) and "starts a new conversation" not in text
    copied = [r for r in rows_of() if r["action"] == "migrate_copied"]
    assert len(copied) == 1 and "stays in place" in copied[0]["reason"]


def test_a_same_profile_migration_writes_the_ledger_entry(w, seen):
    """The ledger entry of a same-profile move is the one a different-profile move writes (so `hk open s1` does not start
    the agent a second time): moved, the conversation's sid, where it went, the release that moved it."""
    one_profile(w)
    conversation(w.c1, "sid-api")
    ok, _ = migrate_to(w, ("api",), dst="s4")
    assert ok is True
    ledger = migrate_ledger.read("s1")
    assert list(ledger) == ["api"]
    entry = ledger["api"]
    assert entry["state"] == "moved" and entry["sid"] == "sid-api" and entry["to"] == "s4"
    assert entry["release"] == migrate_ledger.release()
    assert set(entry) == set(migrate_ledger.KEYS) and isinstance(entry["at"], (int, float))


def test_a_different_profile_migration_writes_the_ledger_entry_of_the_same_shape(w, seen):
    """The control of the test above: between two profiles the entry has the same keys, state and release."""
    ok, _ = migrate_to(w, ("api",), dst="s2")
    assert ok is True
    ledger = migrate_ledger.read("s1")
    assert list(ledger) == ["api"]
    entry = ledger["api"]
    assert entry["state"] == "moved" and entry["sid"] == "sid-api" and entry["to"] == "s2"
    assert entry["release"] == migrate_ledger.release()
    assert set(entry) == set(migrate_ledger.KEYS) and isinstance(entry["at"], (int, float))


def test_a_different_profile_in_fresh_mode_with_a_fresh_state_file_does_not_resume(w, seen):
    """The control of the test above: the same agent between two profiles starts a new conversation."""
    ok, p = migrate_to(w, ("api",), dst="s2")
    m, cfg = marker("s2"), cfg_of()
    assert ok is True and "resume" not in m["wound"]["api"]
    assert handoff.continues(cfg, "api", m["wound"], m["moved"]) is False
    text, _ = handoff.resume_prompt(cfg, p, p["move"][0], m["wound"], m["moved"], tail=False)
    assert text.startswith(NEW.format(to="s2"))
    assert handoff.resume_prompt(cfg, p, p["move"][0], {"api": {**m["wound"]["api"], "resume": True}},
                                 m["moved"], tail=False)[0].startswith(RESUME.format(to="s2"))


def test_the_cold_cache_row_is_for_a_handoff_that_fell_back_to_resume_not_for_a_resume_by_design(w):
    cfg, p = cfg_of(), plan_of(w, ("api",))
    moved = {"api": ["projects/-api/sid-api.jsonl"]}
    stale = {"api": {"fresh_ok": False}}
    handoff.log_resumed(cfg, p, {"api": {**stale["api"], "resume": True}}, moved)
    assert not compact.log_path().exists()
    handoff.log_resumed(cfg, p, stale, moved)                       # the control: the same agent without the mark
    assert [r["reason"] for r in rows_of() if r["action"] == "migrate_fallback"] == [
        "state file not confirmed: the conversation is resumed (herdr-kit 0.0.0 abc)"]


def test_continues_is_true_for_a_resume_wound_only_with_a_moved_conversation(w):
    cfg = cfg_of()
    assert handoff.continues(cfg, "api", {"api": {"fresh_ok": True, "resume": True}}, {"api": ["x"]}) is True
    assert handoff.continues(cfg, "api", {"api": {"fresh_ok": True}}, {"api": ["x"]}) is False
    assert handoff.continues(cfg, "api", {"api": {"fresh_ok": True, "resume": True}}, {"api": None}) is False


# --- two profiles: only the agent's own files ------------------------------------------------------------------

def test_different_profile_copies_only_the_agents_own_files(w, seen):
    c1, c2 = w.c1, w.c2
    paths = conversation(c1, "sid-api")
    put(c1, "projects/-api/memory/m.md", "memory of c1")
    put(c1, "settings.json", "{\"c1\": true}")
    put(c1, "plugins/p.json", "p1")
    put(c2, "projects/-api/sid-api.jsonl", "older")
    put(c2, "projects/-web/sid-web.jsonl", "web at the target")
    put(c2, "projects/-api/memory/n.md", "memory of c2")
    put(c2, "plugins/q.json", "q2")
    put(c2, "hooks/h.sh", "hook")
    src_before, dst_before = tree(c1), tree(c2)
    ok, _ = migrate_to(w, ("api",), dst="s2")
    assert ok is True and seen[0].go == ["api"]
    assert tree(c1) == src_before                                        # the source is left in place
    after = tree(c2)
    bak = [k for k in after if ".bak-" in k]
    assert bak == [f"{paths[0].replace('sid-x', 'sid-api')}.bak-{bak[0].rsplit('.bak-', 1)[1]}"] and re.fullmatch(
        r"\d{8}T\d{6}", bak[0].rsplit(".bak-", 1)[1])
    assert after[bak[0]] == b"older"
    assert {k for k in dst_before if dst_before[k] != after.get(k)} == {"projects/-api/sid-api.jsonl"}
    assert set(after) - set(dst_before) == {bak[0], "projects/-api/sid-api/sub.txt", "file-history/sid-api/h1",
                                            "tasks/sid-api/t1"}
    assert after["projects/-api/sid-api.jsonl"] == (c1 / "projects/-api/sid-api.jsonl").read_bytes()
    assert marker("s2")["moved"]["api"] == ["projects/-api/sid-api.jsonl", "projects/-api/sid-api",
                                            "file-history/sid-api", "tasks/sid-api"]


# --- the fresh and the resume mode ------------------------------------------------------------------------------

@pytest.mark.parametrize("mode, stale, resumes, precompacts", [
    ("fresh", False, False, 1), ("resume", False, True, 1), ("fresh", True, True, 1)])
def test_fresh_and_resume_modes(home, write_config, monkeypatch, mode, stale, resumes, precompacts):
    w = W(home, write_config, monkeypatch, CONFIG + f'\n[handoff]\nconversation = "{mode}"\n')
    ran = []
    monkeypatch.setattr(handoff, "precompact", lambda cfg, p: ran.append(p["to"]))
    if stale:                                       # READY names a state file written before the notice
        old = home / "old.md"
        old.write_text("# state\n## Background tasks\n- none\n")
        os.utime(old, (1_000_000_000, 1_000_000_000))
        w.e.replies["api"] = f"READY-FOR-HANDOFF id={{id}} state={old}"
    ok, p = migrate_to(w, ("api",), dst="s2")
    m, cfg = marker("s2"), cfg_of()
    assert ok is True and len(ran) == precompacts
    assert m["wound"]["api"]["fresh_ok"] is (not stale)
    assert handoff.continues(cfg, "api", m["wound"], m["moved"]) is resumes
    text, _ = handoff.resume_prompt(cfg, p, p["move"][0], m["wound"], m["moved"], tail=False)
    assert text.startswith((RESUME if resumes else NEW).format(to="s2"))


def test_a_transcript_missing_in_the_source_starts_fresh_from_the_state_file(w, seen):
    (w.c1 / "projects/-api/sid-api.jsonl").unlink()
    ok, p = migrate_to(w, ("api", "web"), dst="s2")
    assert ok is True and seen[0].moved == {"api": None, "web": ["projects/-web/sid-web.jsonl"]}
    assert seen[0].report["api"]["note"] == "conversation not moved: fresh start from the state file"
    assert seen[0].report["web"]["note"] == ""
    m = marker("s2")
    assert m["moved"]["api"] is None and handoff.continues(cfg_of(), "api", m["wound"], m["moved"]) is False
    assert handoff.resume_prompt(cfg_of(), p, p["move"][0], m["wound"], m["moved"], tail=False)[0].startswith(
        LOST.format(to="s2"))
    assert [r["reason"] for r in rows_of() if r["agent"] == "api" and r["action"] == "migrate_fallback"] == [
        "no transcript copied: fresh start from the state file (herdr-kit 0.0.0 abc)"]


def test_a_copy_error_starts_that_agent_fresh_and_the_other_is_still_copied(w, seen, monkeypatch):
    real = handoff.copy_conversation

    def copy(src, dst, sid, stamp):
        if sid == "sid-api":
            raise OSError("disk full")
        return real(src, dst, sid, stamp)
    monkeypatch.setattr(handoff, "copy_conversation", copy)
    ok, _ = migrate_to(w, ("api", "web"), dst="s2")
    assert ok is True and seen[0].moved == {"api": None, "web": ["projects/-web/sid-web.jsonl"]}
    assert seen[0].report["api"]["note"] == "conversation not moved: fresh start from the state file"
    assert (w.c2 / "projects/-web/sid-web.jsonl").exists() and not (w.c2 / "projects/-api").exists()
    warn = [r["reason"] for r in rows_of() if r["action"] == "migrate_warning" and "not copied" in r["reason"]]
    assert len(warn) == 1 and "disk full" in warn[0]
    assert sorted(migrate_ledger.read("s1")) == ["api", "web"]       # both moved: api starts with a new conversation


# --- folder trust -----------------------------------------------------------------------------------------------

def trusted(profile):
    d = json.loads((profile / ".claude.json").read_text())
    return {k for k, v in d["projects"].items() if v.get("hasTrustDialogAccepted")}


def with_cwds(p, **cwds):
    for a in p["move"]:
        if a["agent"] in cwds:
            a["cwd"] = cwds[a["agent"]]
    return p


def test_trust_is_copied_for_the_going_agents_folders_only_with_a_bak(w, seen):
    home = w.home
    for name in ("api", "web"):
        (home / name / "sub").mkdir()
    both = {str(home / n): {"hasTrustDialogAccepted": True} for n in ("api", "web")}
    both.update({str(home / n / "sub"): {"hasTrustDialogAccepted": True} for n in ("api", "web")})
    put(w.c1, ".claude.json", json.dumps({"projects": both, "numStartups": 7}))
    old = json.dumps({"theme": "dark", "projects": {"/other": {"hasTrustDialogAccepted": True, "keep": 1}}})
    put(w.c2, ".claude.json", old)
    w.e.replies["web"] = "DEFER-HANDOFF id={id}"                      # web is selected and stays
    p = plan_of(w, ("api", "web"))
    with_cwds(p, api=str(home / "api" / "sub"), web=str(home / "web" / "sub"))
    assert migrate.run(cfg_of(), p) is True and seen[0].go == ["api"]
    assert trusted(w.c2) == {"/other", str(home / "api"), str(home / "api" / "sub")}
    d = json.loads((w.c2 / ".claude.json").read_text())
    assert d["theme"] == "dark" and d["projects"]["/other"]["keep"] == 1 and "numStartups" not in d
    baks = list(w.c2.glob(".claude.json.bak-*"))
    assert len(baks) == 1 and baks[0].read_text() == old
    assert (w.c1 / ".claude.json").read_text() == json.dumps({"projects": both, "numStartups": 7})
    assert any(r["action"] == "migrate_trust" for r in rows_of())


def test_trust_of_a_folder_with_a_space_and_a_symlink_is_copied(home, write_config, monkeypatch):
    real, link = home / "real api", home / "link api"
    config_text = CONFIG.replace('path = "~/api"', 'path = "~/link api"')
    w = W(home, write_config, monkeypatch, config_text)
    (real / "sub dir").mkdir(parents=True)
    link.symlink_to(real)
    put(w.c1, ".claude.json", json.dumps({"projects": {str(real): {"hasTrustDialogAccepted": True}}}))
    p = plan_of(w, ("api",))
    with_cwds(p, api=str(real / "sub dir"))
    assert migrate.run(cfg_of(), p) is True
    assert trusted(w.c2) == {str(link), str(real / "sub dir")}


def test_trust_failure_is_a_warning_and_the_move_goes_on(w, seen):
    put(w.c1, ".claude.json", "{not json")
    ok, _ = migrate_to(w, ("api",), dst="s2")
    assert ok is True and seen[0].go == ["api"] and marker("s2")["moved"]["api"]
    assert any("folder trust not copied" in r["reason"] for r in rows_of())


# --- the probe gate ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("probe", [None, STUCK])
def test_probe_none_refuses_same_profile_at_plan_and_again_at_the_start_of_the_run(w, probe, monkeypatch):
    one_profile(w, probe=NOT)
    p = plan_of(w, ("api",), dst="s4")                                   # planned while a probe result existed
    assert p["refusals"] == []
    monkeypatch.setattr(migrate, "PROBE", probe)
    assert w.plan("agents", {"api"}, dst="s4")["refusals"] != []
    assert migrate.run(cfg_of(), p) is False
    assert w.writes() == [] and compact.holds() == {} and typed(w) == []
    assert any(migrate.SHARED.format(src="s1", dst="s4") in text for _, text in w.e.alarms)
    assert marker("s4") is None and migrate_ledger.read("s1") == {}


def test_the_same_run_goes_ahead_with_a_probe_result(w, seen):
    """The positive control of the test above."""
    one_profile(w, probe=NOT)
    ok, _ = migrate_to(w, ("api",), dst="s4")
    assert ok is True and seen[0].go == ["api"] and list(migrate_ledger.read("s1")) == ["api"]


def forgetting(w, only=None, raises=None):
    """`pane forget <pane>` is the probe's clear command in these tests: it takes the pane's record off (only the panes
    in `only`, when given) or raises `raises`. Returns the list of every call, in order."""
    inner = w.fake.call
    seq = []

    def call(sname, *args, **kw):
        seq.append((sname, args))
        if args[:2] == ("pane", "forget"):
            if raises:
                raise raises
            if only is None or args[2] in only:
                w.fake.by_pane(sname, args[2]).pop("agent_session", None)
            return {"result": {}}
        return inner(sname, *args, **kw)
    w.monkeypatch.setattr(herdr, "call", call)
    return seq


def test_probe_survives_and_clears_then_the_record_is_cleared_and_read_back(w, seen):
    one_profile(w, probe=CLEARS, survives=True)
    seq = forgetting(w)
    ok, p = migrate_to(w, ("api", "web"), dst="s4")
    assert ok is True and sorted(seen[0].go) == ["api", "web"] and [a["agent"] for a in p["move"]] == ["api", "web"]
    forgets = [a for _, a in seq if a[:2] == ("pane", "forget")]
    assert sorted(forgets) == sorted([("pane", "forget", w.pane("api")), ("pane", "forget", w.pane("web"))])
    for pane, name in ((w.pane("api"), "api"), (w.pane("web"), "web")):
        at = seq.index(("s1", ("pane", "forget", pane)))
        exit_at = max(i for i, (_, a) in enumerate(seq) if a[:3] == ("agent", "prompt", name))
        assert exit_at < at < max(i for i, (_, a) in enumerate(seq) if a[:2] == ("pane", "list"))
    shown = {x["pane_id"] for x in w.fake.call("s1", "pane", "list")["result"]["panes"] if "agent_session" in x}
    assert shown == {w.pane("ops")}                                          # the agent that stays in s1 keeps its
    assert marker("s4").get("blocked", {}) == {}


def test_a_record_that_is_still_there_after_the_clear_blocks_that_agents_start(w, seen):
    one_profile(w, probe=CLEARS, survives=True)
    forgetting(w, only={w.pane("web")})                                  # the clear works for web only
    ok, p = migrate_to(w, ("api", "web"), dst="s4")
    assert ok is True and [a["agent"] for a in p["move"]] == ["web"]
    assert sorted(seen[0].moved) == ["api", "web"] and "api" not in seen[0].report["web"]["note"]
    assert "agent_session" in seen[0].report["api"]["note"] and seen[0].report["web"]["note"] == ""
    assert sorted(marker("s4")["blocked"]) == ["api"] and sorted(m["agent"] for m in marker("s4")["move"]) == [
        "api", "web"]
    assert sorted(migrate_ledger.read("s1")) == ["api", "web"]
    assert {e["state"] for e in migrate_ledger.read("s1").values()} == {"moved"}
    assert [t for s, t in w.e.alarms if "api" in t and "agent_session" in t and s == "s4"]
    assert not [t for s, t in w.e.alarms if "web: s1's pane" in t]


def test_probe_survives_with_no_clear_refuses_same_profile_but_runs_different_profile(w, seen):
    w.monkeypatch.setattr(migrate, "PROBE", STUCK)
    ok, p = migrate_to(w, ("api",), dst="s2")                            # two profiles: two files, not one
    assert ok is True and seen[0].go == ["api"] and [a["agent"] for a in p["move"]] == ["api"]
    assert "blocked" not in marker("s2") or marker("s2")["blocked"] == {}
    assert "agent_session" in w.fake.by_pane("s1", w.pane("api"))                          # the ghost pane stays


@pytest.mark.parametrize("survives, goes", [(True, []), (False, ["api", "web"])])
def test_a_pane_that_still_shows_the_record_is_not_started_in_to_even_with_the_measured_probe(w, seen, survives, goes):
    """The shipped probe (no monkeypatch) clears nothing: the read-back of `pane list` before the start in <to> is what
    guards the case that was not measured (a record that outlived the server)."""
    w.fake.sessions["s4"]["running"] = True
    w.fake.session_survives_exit = survives
    assert migrate.PROBE is not None and migrate.PROBE["clear"] is None and not migrate.probe_missing()
    ok, p = migrate_to(w, ("api", "web"), dst="s4")
    assert ok is bool(goes) and [a["agent"] for a in p["move"]] == goes
    assert sorted(marker("s4").get("blocked", {})) == ([] if goes else ["api", "web"])
    assert (any("agent_session" in seen[0].report[n]["note"] for n in ("api", "web"))) is bool(not goes)


@pytest.mark.parametrize("survives, goes", [(True, []), (False, ["api", "web"])])
def test_probe_says_it_does_not_survive_and_the_read_back_still_guards(w, seen, survives, goes):
    one_profile(w, probe=NOT, survives=survives)
    ok, p = migrate_to(w, ("api", "web"), dst="s4")
    assert ok is bool(goes) and [a["agent"] for a in p["move"]] == goes
    assert sorted(marker("s4").get("blocked", {})) == ([] if goes else ["api", "web"])


def test_a_record_that_vanished_is_tolerated_by_both_clears(w, seen):
    """The real CLI probably answers agent_not_found for a record that left `agent list`; the fake does nothing."""
    one_profile(w, probe=CLEARS, survives=True)
    w.fake.record_vanishes_on_exit = True
    forgetting(w, raises=herdr.HerdrError("herdr pane forget failed: agent_not_found"))
    ok, p = migrate_to(w, ("api",), dst="s4")
    assert ok is False and p["move"] == [] and sorted(marker("s4")["blocked"]) == ["api"]
    assert any("clear" in r["reason"] and "agent_not_found" in r["reason"] for r in rows_of()
               if r["action"] == "migrate_warning")


# --- clear_ended_name and the read-back of the pane -------------------------------------------------------------------------------

def renames(w):
    return [a for _, a in w.fake.calls if a[:2] == ("agent", "rename")]


def r_of(w, agent="api"):
    return {"session": "s1", "agent": agent, "pane": w.pane(agent), "cdir": str(w.c1), "sid": f"sid-{agent}"}


def test_clear_ended_name_touches_only_this_panes_own_ended_record(w):
    # a live agent in the pane: no rename
    assert migrate.clear_ended_name(r_of(w)) is False and renames(w) == []
    # a record of another pane under this pane's id
    w.fake.call("s1", "agent", "prompt", "api", "/exit")
    inner = herdr.call

    def other(sname, *args, **kw):
        if args[:2] == ("agent", "get"):
            return {"result": {"agent": {**w.fake.agent("s1", "api"), "pane_id": "w9:p1"}}}
        return inner(sname, *args, **kw)
    w.monkeypatch.setattr(herdr, "call", other)
    assert migrate.clear_ended_name(r_of(w)) is False and renames(w) == []
    w.monkeypatch.setattr(herdr, "call", inner)
    # an ended record that is not `done`
    w.fake.agent("s1", "api")["agent_status"] = "idle"
    assert migrate.clear_ended_name(r_of(w)) is False and renames(w) == []
    # a record that is `done` while claude still runs in the pane
    w.fake.agent("s1", "api")["agent_status"] = "done"
    w.fake.agent("s1", "api")["exited"] = False
    assert migrate.clear_ended_name(r_of(w)) is False and renames(w) == []
    # the positive control: its own ended record
    w.fake.agent("s1", "api")["exited"] = True
    assert migrate.clear_ended_name(r_of(w)) is True
    assert renames(w) == [("agent", "rename", w.pane("api"), "--clear")] and w.fake.by_pane("s1", w.pane("api"))["name"] is None


def test_clear_ended_name_tolerates_a_record_that_is_gone_or_a_refused_rename(w):
    api, web = r_of(w, "api"), r_of(w, "web")
    w.fake.record_vanishes_on_exit = True
    w.fake.call("s1", "agent", "prompt", "api", "/exit")
    assert migrate.clear_ended_name(api) is False and renames(w) == []              # `agent get` answers nothing
    w.fake.record_vanishes_on_exit = False
    w.fake.call("s1", "agent", "prompt", "web", "/exit")
    inner = herdr.call

    def refuse(sname, *args, **kw):
        if args[:2] == ("agent", "rename"):
            raise herdr.HerdrError("herdr agent rename failed: agent_not_found")
        if args[:2] == ("agent", "get") and args[2] == api["pane"]:
            raise herdr.HerdrError("herdr agent get failed: agent_not_found")
        return inner(sname, *args, **kw)
    w.monkeypatch.setattr(herdr, "call", refuse)
    assert migrate.clear_ended_name(web) is False                                    # the rename is refused
    assert migrate.clear_ended_name(api) is False                                    # the record is not found


def test_shown_is_false_only_for_a_pane_that_no_longer_shows_its_conversation_and_none_when_herdr_is_silent(w):
    a = {"agent": "api", "pane": w.pane("api")}
    p = {"from": "s1"}
    assert migrate.shown(p, a) is True                                           # a live agent's pane shows it
    w.fake.session_survives_exit = False
    w.fake.call("s1", "agent", "prompt", "api", "/exit")
    assert migrate.shown(p, a) is False
    assert migrate.shown(p, {"agent": "x", "pane": "w9:p9"}) is False            # no such pane: nothing shows it
    w.fake.call("s1", "agent", "prompt", "web", "/exit")
    w.fake.agent("s1", "web")["agent_session"] = {"value": "sid-web"}
    assert migrate.shown(p, {"agent": "web", "pane": w.pane("web")}) is True

    def down(sname, *args, **kw):
        raise herdr.HerdrError("herdr pane list failed: gone")
    w.monkeypatch.setattr(herdr, "call", down)
    assert migrate.shown(p, a) is None                                            # a Herdr that does not answer: not known


# --- a claude process that outlives /exit -----------------------------------------------------------------------

def procs_of(w, *panes):
    live = {"on": True, "asked": []}

    def claude_procs(sname, cdir):
        live["asked"].append((sname, cdir))
        return [(4000 + i, pane) for i, pane in enumerate(panes)] if live["on"] else []
    w.monkeypatch.setattr(handoff, "claude_procs", claude_procs)
    return live


def test_wait_gone_returns_only_the_panes_whose_claude_outlived_the_wait(w):
    p = plan_of(w)
    src = cfg_of().session("s1")
    ops = w.pane("ops")
    live = procs_of(w, w.pane("api"), ops, "")            # ops stays in s1 on purpose; "" is a process with no pane
    start = w.e.clock[0]
    assert migrate.wait_gone(p, src, {w.pane("api"), w.pane("web")}) == {w.pane("api")}
    assert w.e.clock[0] - start >= handoff.EXIT_SECONDS
    assert live["asked"][0] == ("s1", str(w.c1))


def test_wait_gone_does_not_wait_when_nothing_is_alive_and_stops_when_it_ends(w):
    p = plan_of(w)
    src = cfg_of().session("s1")
    panes = {w.pane("api"), w.pane("web")}
    live = procs_of(w)
    start = w.e.clock[0]
    assert migrate.wait_gone(p, src, panes) == set() and w.e.clock[0] == start
    live = procs_of(w, w.pane("api"))                       # it ends 10 s later: no wait to the end
    inner = handoff.claude_procs

    def ending(sname, cdir):
        return inner(sname, cdir) if w.e.clock[0] - start < 10 else []
    w.monkeypatch.setattr(handoff, "claude_procs", ending)
    assert migrate.wait_gone(p, src, panes) == set()
    assert 10 <= w.e.clock[0] - start < handoff.EXIT_SECONDS and live["on"]


def test_a_process_that_outlived_the_exit_wait_is_held_back_and_nothing_is_typed_to_its_pane(w, seen):
    """M3: a shell is in front of the pane (the exit took) but a claude process of it is still ending: the agent is
    neither told to stay (that text would be typed into a shell) nor started (a second writer): it waits."""
    procs_of(w, w.pane("api"))
    ok, p = migrate_to(w)
    assert ok is True and seen[0].go == ["api", "web"] and seen[0].moved == {"web": ["projects/-web/sid-web.jsonl"]}
    assert [a["agent"] for a in p["move"]] == ["web"] and p["stayed"] == {}
    assert sorted(migrate_ledger.read("s1")) == ["api", "web"]                 # the entry still says moved
    assert {e["state"] for e in migrate_ledger.read("s1").values()} == {"moved"}
    m = marker("s2")
    assert sorted(a["agent"] for a in m["move"]) == ["api", "web"] and sorted(m["progress"]) == ["api", "web"]
    assert sorted(m["blocked"]) == ["api"] and "still ending" in m["blocked"]["api"] and sorted(m["moved"]) == ["web"]
    assert typed(w, "api")[-1] == "/exit"                                      # nothing typed after the exit
    assert not (w.c2 / "projects/-api").exists() and (w.c2 / "projects/-web/sid-web.jsonl").exists()
    assert [t for s, t in w.e.alarms if s == "s2" and "api" in t and "still ending" in t]


def test_every_process_outliving_the_exit_holds_every_agent_back_and_keeps_the_marker(w, seen):
    procs_of(w, w.pane("api"), w.pane("web"))
    ok, p = migrate_to(w)
    assert ok is False and p["move"] == [] and seen[0].moved == {}
    assert sorted(migrate_ledger.read("s1")) == ["api", "web"] and sorted(marker("s2")["blocked"]) == ["api", "web"]
    assert not (w.c2 / "projects").exists() and typed(w, "api")[-1] == "/exit" and typed(w, "web")[-1] == "/exit"
    texts = [t for _, t in w.e.alarms]
    assert len(texts) == 1                                                        # one alarm for all the held-back agents
    assert texts[0].startswith("hk migrate s1 -> s2: moved 0 of 2; api: ") and "web: " in texts[0]
    assert "`hk open s2` if it is not running" in texts[0]


def test_without_a_process_left_both_go_and_are_copied(w, seen):
    """The control of the two tests above."""
    procs_of(w)
    ok, p = migrate_to(w)
    assert ok is True and [a["agent"] for a in p["move"]] == ["api", "web"] and p.get("stayed") == {}
    assert sorted(migrate_ledger.read("s1")) == ["api", "web"]
