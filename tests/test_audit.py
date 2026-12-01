# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk audit startup` measurements: what a project loads at Claude Code startup (read-only)."""
import os

import pytest

from herdr_kit import audit


def test_slug_replaces_slash_and_dot():
    assert audit.slug("/a/b.c/d") == "-a-b-c-d"


def test_claude_md_follows_imports_once(tmp_path):
    (tmp_path / "CLAUDE.md").write_text("\n".join(["one", "@b.md", "three"]) + "\n")
    (tmp_path / "b.md").write_text("\n".join(["x", "@CLAUDE.md"]) + "\n")
    r = audit.claude_md(tmp_path)
    assert len(r["files"]) == 2
    assert r["lines"] == 3 + 2
    assert r["bytes"] == sum(f["bytes"] for f in r["files"])
    assert not any(f["outside"] for f in r["files"])


def test_import_outside_project_is_marked(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    out = tmp_path / "outside.md"
    out.write_text("a\nb\n")
    (proj / "CLAUDE.md").write_text("\n".join(["hi", f"@{out}", "@missing.md", "```", "@fenced.md", "```"]) + "\n")
    r = audit.claude_md(proj)
    flags = {os.path.basename(f["path"]): f["outside"] for f in r["files"]}
    assert flags == {"CLAUDE.md": False, "outside.md": True}


def test_import_depth_limit_is_five(tmp_path):
    for i in range(8):
        (tmp_path / f"f{i}.md").write_text(f"@f{i + 1}.md\n")
    (tmp_path / "CLAUDE.md").write_text("@f0.md\n")
    names = [os.path.basename(f["path"]) for f in audit.claude_md(tmp_path)["files"]]
    assert names == ["CLAUDE.md", "f0.md", "f1.md", "f2.md", "f3.md", "f4.md"]


def test_unscoped_rules_lists_files_without_paths(tmp_path):
    rules = tmp_path / ".claude" / "rules" / "sub"
    rules.mkdir(parents=True)
    (tmp_path / ".claude" / "rules" / "a.md").write_text("no frontmatter\n")
    (rules / "b.md").write_text("---\npaths:\n  - src/**\n---\nbody\n")
    (rules / "c.md").write_text("---\ndescription: x\n---\nbody\n")
    assert audit.unscoped_rules(tmp_path) == [".claude/rules/a.md", ".claude/rules/sub/c.md"]


def test_memory_over_25k_is_truncated_and_shared_symlink_counted_once(tmp_path):
    proj = tmp_path / "work" / "my.proj"
    proj.mkdir(parents=True)
    a, b, c = (tmp_path / n for n in ("a", "b", "c"))
    mem = a / "projects" / audit.slug(str(proj.resolve())) / "memory"
    mem.mkdir(parents=True)
    (mem / "MEMORY.md").write_text("x" * 100 + "\n" + "y" * 26000 + "\n")
    (b / "projects").mkdir(parents=True)
    (b / "projects" / audit.slug(str(proj.resolve()))).symlink_to(a / "projects" / audit.slug(str(proj.resolve())))
    c.mkdir()
    r = audit.memory(proj, [a, b, c])
    assert r["truncated"] is True
    assert r["lines"] == 2
    assert r["bytes"] == 100 + 26000 + 2
    assert r["profiles"] == ["a", "b"]


def test_memory_missing_is_zero(tmp_path):
    r = audit.memory(tmp_path, [tmp_path / "none"])
    assert r == {"bytes": 0, "lines": 0, "truncated": False, "profiles": [], "loaded_bytes": 0}


def test_memory_over_200_lines_is_truncated(tmp_path):
    cfg = tmp_path / "cfg"
    mem = cfg / "projects" / audit.slug(str(tmp_path.resolve())) / "memory"
    mem.mkdir(parents=True)
    (mem / "MEMORY.md").write_text("l\n" * 201)
    assert audit.memory(tmp_path, [cfg])["truncated"] is True


def test_mcp_servers_counts_and_unreadable(tmp_path):
    assert audit.mcp_servers(tmp_path) == 0
    (tmp_path / ".mcp.json").write_text('{"mcpServers": {"a": {}, "b": {}}}')
    assert audit.mcp_servers(tmp_path) == 2
    (tmp_path / ".mcp.json").write_text("{nope")
    assert audit.mcp_servers(tmp_path) == "unreadable"


def test_non_utf8_claude_md_is_counted(tmp_path):
    (tmp_path / "CLAUDE.md").write_bytes(b"caf\xe9\n\xff\xfe\nend\n")
    r = audit.claude_md(tmp_path)
    assert r["lines"] == 3 and r["bytes"] == 12


def test_audit_writes_nothing(tmp_path):
    proj = tmp_path / "p"
    (proj / ".claude" / "rules").mkdir(parents=True)
    (proj / "CLAUDE.md").write_text("@b.md\n")
    (proj / "b.md").write_text("b\n")
    (proj / ".claude" / "rules" / "r.md").write_text("r\n")
    (proj / ".mcp.json").write_text("{}")
    cfg = tmp_path / "cfg"
    mem = cfg / "projects" / audit.slug(str(proj.resolve())) / "memory"
    mem.mkdir(parents=True)
    (mem / "MEMORY.md").write_text("m\n")

    def snap():
        return sorted((str(p), p.stat().st_mtime_ns) for p in tmp_path.rglob("*"))

    before = snap()
    audit.claude_md(proj)
    audit.unscoped_rules(proj)
    audit.memory(proj, [cfg])
    audit.mcp_servers(proj)
    audit.enabled_plugins(proj, cfg)
    audit.descriptions(proj, cfg)
    assert snap() == before


def test_import_reached_deep_first_is_expanded_from_its_shallowest_depth(tmp_path):
    (tmp_path / "CLAUDE.md").write_text("\n".join(["@a.md", "@X.md"]) + "\n")
    for cur, nxt in zip("abc", "bcd", strict=True):
        (tmp_path / f"{cur}.md").write_text(f"@{nxt}.md\n")
    (tmp_path / "d.md").write_text("@X.md\n")  # X is at depth 5 here, depth 1 directly
    (tmp_path / "X.md").write_text("@Y.md\n")
    (tmp_path / "Y.md").write_text("y\n")
    names = {os.path.basename(f["path"]) for f in audit.claude_md(tmp_path)["files"]}
    assert "Y.md" in names


def test_bom_before_frontmatter_keeps_rule_scoped(tmp_path):
    rules = tmp_path / ".claude" / "rules"
    rules.mkdir(parents=True)
    (rules / "scoped.md").write_bytes("﻿---\npaths: src/**\n---\nbody\n".encode())
    assert audit.unscoped_rules(tmp_path) == []


def test_lines_split_on_newline_only(tmp_path):
    (tmp_path / "CLAUDE.md").write_text("a\x0cb c\nd\n")
    assert audit.claude_md(tmp_path)["lines"] == 2


# --- first-call context and `hk audit startup` ---

import json  # noqa: E402
import time  # noqa: E402
from types import SimpleNamespace  # noqa: E402


def _tx(path, lines, mtime=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(ln if isinstance(ln, str) else json.dumps(ln) for ln in lines) + "\n")
    if mtime:
        os.utime(path, (mtime, mtime))


def _asst(inp, read=0, write=0):
    return {"type": "assistant", "message": {"usage": {"input_tokens": inp, "cache_read_input_tokens": read,
                                                       "cache_creation_input_tokens": write, "output_tokens": 9}}}


def test_first_context_skips_lines_without_usage(tmp_path):
    f = tmp_path / "projects" / "-p" / "s.jsonl"
    _tx(f, [{"type": "summary"}, "not json", {"type": "assistant", "message": {}}, _asst(1, 20, 3), _asst(999)])
    assert audit.first_contexts([tmp_path], 0) == {"-p": [24]}


def test_first_context_ignores_subagent_transcripts(tmp_path):
    base = tmp_path / "projects" / "-p"
    _tx(base / "main.jsonl", [_asst(10)])
    _tx(base / "subagents" / "a.jsonl", [_asst(500)])
    _tx(base / "s" / "subagents" / "b.jsonl", [_asst(700)])
    assert audit.first_contexts([tmp_path], 0) == {"-p": [10]}


def test_first_context_window_by_mtime(tmp_path):
    base = tmp_path / "projects" / "-p"
    _tx(base / "old.jsonl", [_asst(5)], mtime=100)
    _tx(base / "new.jsonl", [_asst(7)], mtime=time.time())
    assert audit.first_contexts([tmp_path], 1000) == {"-p": [7]}


def _cfg(*projects):
    return SimpleNamespace(projects=[SimpleNamespace(name=n, path=str(p)) for n, p in projects])


def _setup_startup(tmp_path, monkeypatch):
    from herdr_kit import spend
    prof = tmp_path / "prof"
    monkeypatch.setattr(spend, "config_dirs", lambda cfg: [str(prof)])
    proj = tmp_path / "work" / "alpha"
    proj.mkdir(parents=True)
    (proj / "CLAUDE.md").write_text("a\nb\n")
    (proj / ".mcp.json").write_text('{"mcpServers": {"x": {}}}')
    for i, n in enumerate((60_000, 70_000, 64_000)):
        _tx(prof / "projects" / audit.slug(str(proj.resolve())) / f"{i}.jsonl", [_asst(n)])
    _tx(prof / "projects" / "-unconfigured" / "z.jsonl", [_asst(1)])
    return proj


def test_missing_project_path_row(tmp_path, monkeypatch, capsys):
    proj = _setup_startup(tmp_path, monkeypatch)
    cfg = _cfg(("alpha", proj), ("ghost", tmp_path / "nope"))
    assert audit.startup(cfg, days=7) == 0
    out = capsys.readouterr().out
    assert "ghost" in out and "missing" in out
    assert "alpha" in out and "64k" in out and "n=3" in out


def test_startup_json_shape(tmp_path, monkeypatch, capsys):
    proj = _setup_startup(tmp_path, monkeypatch)
    cfg = _cfg(("alpha", proj), ("ghost", tmp_path / "nope"))
    assert audit.startup(cfg, days=7, as_json=True) == 0
    rows = {r["project"]: r for r in json.loads(capsys.readouterr().out)}
    a = rows["alpha"]
    assert a["first_call_median"] == 64_000 and a["first_call_n"] == 3
    assert a["claude_md"]["lines"] == 2 and a["mcp"] == 1
    assert set(a) >= {"unscoped_rules", "memory", "missed"}
    assert rows["ghost"]["missing"] is True


def test_startup_writes_nothing(tmp_path, monkeypatch, capsys):
    proj = _setup_startup(tmp_path, monkeypatch)
    before = {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*")}
    audit.startup(_cfg(("alpha", proj)), days=7)
    assert before == {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*")}


def test_first_context_skips_zero_usage_line(tmp_path):
    f = tmp_path / "projects" / "-p" / "s.jsonl"
    _tx(f, [_asst(0), _asst(5, 10)])
    assert audit.first_contexts([tmp_path], 0) == {"-p": [15]}


# --- final review fixes ---

def test_slug_replaces_every_non_alphanumeric():
    assert audit.slug("/a/my_proj x/b.c-d") == "-a-my-proj-x-b-c-d"


def test_claude_md_counts_local_file_and_ancestors_as_outside(tmp_path):
    (tmp_path / "CLAUDE.md").write_text("up1\nup2\nup3\n")
    (tmp_path / "CLAUDE.local.md").write_text("up\n")
    proj = tmp_path / "mid" / "proj"
    proj.mkdir(parents=True)
    (proj / "CLAUDE.md").write_text("a\nb\n")
    (proj / "CLAUDE.local.md").write_text("l\n")
    (tmp_path / "mid" / "CLAUDE.md").write_text("@imp.md\n")
    (tmp_path / "mid" / "imp.md").write_text("i\ni\n")
    r = audit.claude_md(proj, stop=tmp_path.parent)
    flags = {os.path.relpath(f["path"], tmp_path.resolve()): f["outside"] for f in r["files"]}
    assert flags == {"mid/proj/CLAUDE.md": False, "mid/proj/CLAUDE.local.md": False,
                     "mid/CLAUDE.md": True, "mid/imp.md": True, "CLAUDE.md": True, "CLAUDE.local.md": True}
    assert r["lines"] == 2 + 1 + 1 + 2 + 3 + 1


def test_memory_is_the_largest_profile_not_the_sum(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    for n in ("a", "b"):
        mem = tmp_path / n / "projects" / audit.slug(str(proj.resolve())) / "memory"
        mem.mkdir(parents=True)
        (mem / "MEMORY.md").write_text("x" * 15 * 1024)
    r = audit.memory(proj, [tmp_path / "a", tmp_path / "b"])
    assert r["bytes"] == 15 * 1024 and r["truncated"] is False


def test_just_over_25k_does_not_read_as_25_kb(tmp_path, monkeypatch, capsys):
    proj = _setup_startup(tmp_path, monkeypatch)
    mem = tmp_path / "prof" / "projects" / audit.slug(str(proj.resolve())) / "memory"
    mem.mkdir(parents=True)
    (mem / "MEMORY.md").write_text("x" * (25 * 1024 + 100))
    audit.startup(_cfg(("alpha", proj)), days=7)
    out = capsys.readouterr().out
    assert "MEMORY 25.1 KB truncated" in out and "MEMORY.md 25.1 KB" in out


def test_cli_audit_startup(home, write_config, monkeypatch, capsys):
    from herdr_kit import cli
    (home / "x").mkdir()
    write_config('[[session]]\nname = "s1"\n[[project]]\nname = "x"\npath = "~/x"\n')
    assert cli.main(["audit", "startup", "--days", "1", "--json"]) in (0, None)
    assert json.loads(capsys.readouterr().out)[0]["project"] == "x"
    with pytest.raises(SystemExit):
        cli.main(["audit", "startup", "--days", "0"])


# --- sources and plugin descriptions ---

def _settings(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def _skill(root, name, text):
    d = root / "skills" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(text)


def _install(cfg, plugin_id, install, scope="user", project_path=None, updated="2026-01-01T00:00:00Z"):
    f = cfg / "plugins" / "installed_plugins.json"
    data = json.loads(f.read_text()) if f.exists() else {"version": 2, "plugins": {}}
    entry = {"scope": scope, "installPath": str(install), "version": "1", "lastUpdated": updated}
    if project_path:
        entry["projectPath"] = str(project_path)
    data["plugins"].setdefault(plugin_id, []).append(entry)
    _settings(f, data)


def test_enabled_plugins_project_overrides_user(tmp_path):
    cfg, proj = tmp_path / "cfg", tmp_path / "proj"
    _settings(cfg / "settings.json", {"enabledPlugins": {"a@m": True, "b@m": True, "c@m": False}, "env": {"K": "x"}})
    _settings(proj / ".claude" / "settings.json", {"enabledPlugins": {"b@m": False, "d@m": True}})
    _settings(proj / ".claude" / "settings.local.json", {"enabledPlugins": {"c@m": True}})
    assert audit.enabled_plugins(proj, cfg) == ["a@m", "c@m", "d@m"]
    assert audit.enabled_plugins(tmp_path / "none", tmp_path / "nocfg") == []
    (cfg / "settings.json").write_text("{nope")
    assert audit.enabled_plugins(proj, cfg) == ["c@m", "d@m"]


def test_descriptions_count_frontmatter_only(tmp_path):
    cfg, proj, inst = tmp_path / "cfg", tmp_path / "proj", tmp_path / "inst"
    proj.mkdir()
    _settings(cfg / "settings.json", {"enabledPlugins": {"p@m": True}})
    _install(cfg, "p@m", inst)
    _skill(inst, "one", "---\nname: one\ndescription: abcd\n---\n" + "body " * 500)
    _skill(inst, "two", "---\nname: two\ndescription: >\n  first line\n  second line\nmodel: x\n---\nbody\n")
    _skill(inst, "three", "no frontmatter at all " * 50)
    _skill(inst, "four", "---\nname: four\ndescription: 'quoted'\n---\n")
    (inst / "agents").mkdir()
    (inst / "agents" / "a.md").write_text("---\nname: ag\ndescription: \"dd\"\n---\nbody\n")
    (inst / "commands").mkdir()
    (inst / "commands" / "c.md").write_text("---\ndescription: cmd\n---\nbody\n")
    _skill(cfg, "mine", "---\nname: mine\ndescription: uu\n---\n")
    _skill(proj / ".claude", "loc", "---\nname: loc\ndescription: pp\n---\n")
    d = audit.descriptions(proj, cfg)
    # name + description values only: one=3+4, two=3+"first line second line"(22), three=0, four=4+6, mine, loc
    assert d["skills"]["count"] == 6
    assert d["skills"]["bytes"] == 7 + (3 + len("first line second line")) + 0 + 10 + (4 + 2) + (3 + 2)
    assert d["agents"] == {"count": 1, "bytes": 2 + 2}
    assert d["commands"] == {"count": 1, "bytes": 3}
    by_id = {p["id"]: p for p in d["plugins"]}
    assert by_id["p@m"] == {"id": "p@m", "bytes": 7 + 25 + 10 + 4 + 3, "installed": True}
    assert by_id["user"]["bytes"] == 6 and by_id["project"]["bytes"] == 5
    assert [p["bytes"] for p in d["plugins"]] == sorted((p["bytes"] for p in d["plugins"]), reverse=True)


def test_descriptions_pick_project_scope_ancestor_and_newest(tmp_path):
    cfg, proj = tmp_path / "cfg", tmp_path / "work" / "proj"
    proj.mkdir(parents=True)
    old, new, other = tmp_path / "old", tmp_path / "new", tmp_path / "other"
    for root, desc in ((old, "o"), (new, "nnnn"), (other, "x" * 99)):
        _skill(root, "s", f"---\nname: s\ndescription: {desc}\n---\n")
    _settings(cfg / "settings.json", {"enabledPlugins": {"p@m": True}})
    _install(cfg, "p@m", old, updated="2026-01-01T00:00:00Z")
    _install(cfg, "p@m", new, scope="project", project_path=tmp_path / "work", updated="2026-02-01T00:00:00Z")
    _install(cfg, "p@m", other, scope="project", project_path=tmp_path / "elsewhere", updated="2026-03-01T00:00:00Z")
    d = audit.descriptions(proj, cfg)
    assert d["plugins"] == [{"id": "p@m", "bytes": 5, "installed": True}]


def test_descriptions_disabled_plugin_not_counted(tmp_path):
    cfg, proj, inst = tmp_path / "cfg", tmp_path / "proj", tmp_path / "inst"
    _skill(inst, "s", "---\nname: s\ndescription: dddd\n---\n")
    _settings(cfg / "settings.json", {"enabledPlugins": {"p@m": True}})
    _settings(proj / ".claude" / "settings.json", {"enabledPlugins": {"p@m": False}})
    _install(cfg, "p@m", inst)
    d = audit.descriptions(proj, cfg)
    assert d["plugins"] == [] and d["skills"] == {"count": 0, "bytes": 0}


def test_descriptions_without_installed_plugins_is_unknown(tmp_path):
    cfg, proj = tmp_path / "cfg", tmp_path / "proj"
    proj.mkdir()
    _settings(cfg / "settings.json", {"enabledPlugins": {"p@m": True}})
    d = audit.descriptions(proj, cfg)
    assert d["plugins"] == [{"id": "p@m", "bytes": 0, "installed": False}]
    (cfg / "plugins").mkdir()
    (cfg / "plugins" / "installed_plugins.json").write_text("{nope")
    assert audit.descriptions(proj, cfg)["plugins"] == [{"id": "p@m", "bytes": 0, "installed": False}]


def test_sources_rest_never_negative():
    desc = {"skills": {"count": 3, "bytes": 4000}, "agents": {"count": 1, "bytes": 400},
            "commands": {"count": 0, "bytes": 0}, "plugins": []}
    row = {"first_call_median": 1500, "claude_md": {"bytes": 4000}, "unscoped_rules_bytes": 400,
           "memory": {"bytes": 800}}
    s = audit.sources(row, desc)
    assert s == {"claude_md": 1000, "rules": 100, "memory": 200, "skills": 1000, "agents": 100, "commands": 0,
                 "rest": 0}
    row["first_call_median"] = 10_000
    assert audit.sources(row, desc)["rest"] == 10_000 - 2400
    row["first_call_median"] = None
    assert audit.sources(row, desc)["rest"] is None


def _setup_sources(tmp_path, monkeypatch):
    proj = _setup_startup(tmp_path, monkeypatch)
    cfg = tmp_path / "prof"
    inst = tmp_path / "inst"
    _skill(inst, "s", "---\nname: s\ndescription: " + "d" * 4000 + "\n---\n")
    _settings(cfg / "settings.json", {"enabledPlugins": {"big@market": True},
                                      "env": {"TOKEN": "SENTINEL-secret-123"}, "apiKeyHelper": "SENTINEL-secret-123"})
    _install(cfg, "big@market", inst)
    return proj


def test_startup_reports_sources_and_plugins(tmp_path, monkeypatch, capsys):
    proj = _setup_sources(tmp_path, monkeypatch)
    audit.startup(_cfg(("alpha", proj)), days=7, as_json=True)
    a = json.loads(capsys.readouterr().out)[0]
    assert a["sources"]["skills"] == 1000 and a["sources"]["rest"] == 64_000 - 1000 - a["sources"]["claude_md"]
    assert a["plugins"] == [{"id": "big@market", "bytes": 4001, "installed": True}]
    audit.startup(_cfg(("alpha", proj)), days=7)
    out = capsys.readouterr().out
    assert "    sources ~tokens: CLAUDE.md 0k  rules 0k  MEMORY 0k  skills 1k (1)  agents 0k (0)  commands 0k (0)  " \
           "rest 63k" in out
    assert "    largest plugins: big 1k" in out


def test_settings_other_keys_never_printed(tmp_path, monkeypatch, capsys):
    proj = _setup_sources(tmp_path, monkeypatch)
    _settings(proj / ".claude" / "settings.local.json", {"env": {"K": "SENTINEL-secret-123"},
                                                         "enabledPlugins": {"big@market": True}})
    audit.startup(_cfg(("alpha", proj)), days=7)
    audit.startup(_cfg(("alpha", proj)), days=7, as_json=True)
    out = capsys.readouterr().out
    assert "SENTINEL" not in out and '"env"' not in out and "apiKeyHelper" not in out


def test_startup_sources_writes_nothing(tmp_path, monkeypatch, capsys):
    proj = _setup_sources(tmp_path, monkeypatch)
    before = {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*")}
    audit.startup(_cfg(("alpha", proj)), days=7)
    audit.startup(_cfg(("alpha", proj)), days=7, as_json=True)
    assert before == {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*")}


# --- fix round 1 ---

def test_commands_counted_recursively(tmp_path):
    cfg, proj = tmp_path / "cfg", tmp_path / "proj"
    (cfg / "commands" / "ns").mkdir(parents=True)
    (cfg / "commands" / "ns" / "c.md").write_text("---\ndescription: abc\n---\n")
    (proj / ".claude" / "commands" / "a" / "b").mkdir(parents=True)
    (proj / ".claude" / "commands" / "a" / "b" / "d.md").write_text("---\ndescription: de\n---\n")
    d = audit.descriptions(proj, cfg)
    assert d["commands"] == {"count": 2, "bytes": 5}


def test_skill_with_disable_model_invocation_is_skipped(tmp_path):
    cfg, proj = tmp_path / "cfg", tmp_path / "proj"
    _skill(cfg, "on", "---\nname: on\ndescription: dd\n---\n")
    _skill(cfg, "off", "---\nname: off\ndescription: dd\ndisable-model-invocation: true\n---\n")
    _skill(cfg, "off2", "---\nname: off2\ndisable-model-invocation: \"true\"\ndescription: dd\n---\n")
    _skill(cfg, "no", "---\nname: no\ndescription: dd\ndisable-model-invocation: false\n---\n")
    assert audit.descriptions(proj, cfg)["skills"] == {"count": 2, "bytes": 4 + 4}


def test_memory_estimate_is_what_loads(tmp_path):
    cfg, proj = tmp_path / "cfg", tmp_path / "proj"
    proj.mkdir()
    mem = cfg / "projects" / audit.slug(str(proj.resolve())) / "memory"
    mem.mkdir(parents=True)
    (mem / "MEMORY.md").write_text("12345678\n" * 300)  # 300 lines of 9 bytes
    row = {"first_call_median": 90_000, "claude_md": {"bytes": 0}, "memory": audit.memory(proj, [cfg])}
    desc = {k: {"count": 0, "bytes": 0} for k in ("skills", "agents", "commands")}
    assert audit.sources(row, desc)["memory"] == 200 * 9 // 4
    (mem / "MEMORY.md").write_text("x" * 100 + "\n" + "y" * 30000 + "\n")
    row["memory"] = audit.memory(proj, [cfg])
    assert audit.sources(row, desc)["memory"] == 25 * 1024 // 4


def _text_for(tmp_path, monkeypatch, capsys):
    proj = _setup_startup(tmp_path, monkeypatch)
    audit.startup(_cfg(("alpha", proj)), days=7)
    return capsys.readouterr().out


def test_text_says_unknown_when_install_list_missing(tmp_path, monkeypatch, capsys):
    proj = _setup_startup(tmp_path, monkeypatch)
    _settings(tmp_path / "prof" / "settings.json", {"enabledPlugins": {"big@market": True}})
    audit.startup(_cfg(("alpha", proj)), days=7)
    out = capsys.readouterr().out
    assert "skills unknown" in out and "skills 0k (0)" not in out
    (tmp_path / "prof" / "plugins").mkdir()
    (tmp_path / "prof" / "plugins" / "installed_plugins.json").write_text("{nope")
    audit.startup(_cfg(("alpha", proj)), days=7)
    assert "skills unknown" in capsys.readouterr().out


def test_text_counts_plugins_not_installed(tmp_path, monkeypatch, capsys):
    proj = _setup_sources(tmp_path, monkeypatch)
    _settings(tmp_path / "prof" / "settings.json", {"enabledPlugins": {"big@market": True, "gone@market": True,
                                                                        "gone2@market": True}})
    audit.startup(_cfg(("alpha", proj)), days=7)
    out = capsys.readouterr().out
    assert "skills 1k (1) (2 not installed)" in out and "unknown" not in out
    audit.startup(_cfg(("alpha", proj)), days=7, as_json=True)
    assert json.loads(capsys.readouterr().out)[0]["plugins_not_installed"] == 2
