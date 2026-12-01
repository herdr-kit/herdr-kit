# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import json
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from herdr_kit import agentcatalog, config
from test_agentguard import BYPASSES


@pytest.fixture(autouse=True)
def _account_home(tmp_path, monkeypatch):
    """`hk agents gh` reads the catalog under the account's home; here that is the isolated home."""
    from herdr_kit import agentgh
    monkeypatch.setattr(agentgh, "_home", lambda: tmp_path)


@pytest.fixture(autouse=True)
def _isolated(home):
    """Never touch the real ~/.config/herdr-kit."""


@pytest.fixture
def templates(tmp_path, monkeypatch):
    d = tmp_path / "tpl"
    d.mkdir()
    (d / "reviewer.md").write_text("Review the diff.\n")
    monkeypatch.setattr(agentcatalog, "TEMPLATES", d)
    return d


def write(text):
    p = agentcatalog.path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def test_absent_catalog_is_none():
    assert agentcatalog.load() is None


def test_loads_agent_and_target(templates):
    write('''
[[agent]]
name = "reviewer"
description = "Reviews."
prompt = "template:reviewer"
tools = ["Read", "Grep"]

[[target]]
name = "demo-project"
dir = "~/projects/demo"
agents = ["reviewer"]
''')
    cat = agentcatalog.load()
    assert cat.agents["reviewer"].body == "Review the diff.\n"
    assert cat.agents["reviewer"].tools == ("Read", "Grep")
    assert cat.targets[0].dir == Path("~/projects/demo").expanduser()
    assert cat.targets[0].agents == ("reviewer",)
    assert not cat.targets[0].direct
    assert cat.path == agentcatalog.path()


def test_body_from_config_agents_dir():
    d = config.config_dir() / "agents"
    d.mkdir(parents=True)
    (d / "x.md").write_text("Body X\n")
    write('[[agent]]\nname = "x"\ndescription = "d"\nprompt = "x.md"\n')
    assert agentcatalog.load().agents["x"].body == "Body X\n"


def test_target_dir_need_not_exist(templates):
    write('[[agent]]\nname = "a"\ndescription = "d"\nprompt = "template:reviewer"\n'
          '[[target]]\nname = "t"\ndir = "/nonexistent/zzz"\nagents = ["a"]\n')
    assert agentcatalog.load().targets[0].dir == Path("/nonexistent/zzz")


def test_errors_are_collected(templates):
    write('''
[[agent]]
name = "reviewer"
description = "d"
prompt = "template:reviewer"
colour = "red"

[[agent]]
name = "Reviewer!"
description = "d"
prompt = "template:reviewer"

[[agent]]
name = "reviewer"
description = "d"
prompt = "template:reviewer"

[[agent]]
name = "badmodel"
description = "d"
prompt = "template:reviewer"
model = "gpt"

[[agent]]
name = "badeffort"
description = "d"
prompt = "template:reviewer"
effort = "huge"

[[agent]]
name = "badmemory"
description = "d"
prompt = "template:reviewer"
memory = "team"

[[agent]]
name = "nobody"
description = "d"
prompt = "nope.md"

[[agent]]
name = "notpl"
description = "d"
prompt = "template:nope"

[[target]]
name = "t-ghost"
dir = "/tmp/a"
agents = ["ghost"]

[[target]]
name = "t-dir1"
dir = "/tmp/same"
agents = ["reviewer"]

[[target]]
name = "t-dir2"
dir = "/tmp/same"
agents = ["reviewer"]

[[target]]
name = "t-dup"
dir = "/tmp/b"
agents = ["reviewer"]

[[target]]
name = "t-dup"
dir = "/tmp/c"
agents = ["reviewer"]
''')
    with pytest.raises(agentcatalog.CatalogError) as e:
        agentcatalog.load()
    errs = e.value.errors
    assert str(e.value) == "\n".join(errs)

    def one(*needles):
        hits = [x for x in errs if all(n in x for n in needles)]
        assert len(hits) == 1, (needles, errs)

    one("reviewer", "colour")
    one("Reviewer!", "name")
    one("reviewer", "duplicate agent")
    one("badmodel", "gpt")
    one("badeffort", "huge")
    one("badmemory", "team")
    one("nobody", "nope.md")
    one("notpl", "nope")
    one("t-ghost", "ghost")
    one("t-dir2", "same", "t-dir1")
    one("t-dup", "duplicate target")
    assert len(errs) == 11


def test_model_inherit_allowed(templates):
    write('[[agent]]\nname = "a"\ndescription = "d"\nprompt = "template:reviewer"\nmodel = "inherit"\n')
    assert agentcatalog.load().agents["a"].model == "inherit"


def test_dir_collision_compares_resolved_paths(templates, tmp_path):
    write('[[agent]]\nname = "a"\ndescription = "d"\nprompt = "template:reviewer"\n'
          f'[[target]]\nname = "t1"\ndir = "{tmp_path}/p"\nagents = ["a"]\n'
          f'[[target]]\nname = "t2"\ndir = "{tmp_path}/q/../p"\nagents = ["a"]\n')
    with pytest.raises(agentcatalog.CatalogError) as e:
        agentcatalog.load()
    assert any("t2" in x and "t1" in x for x in e.value.errors)


def test_invalid_dir_is_an_error_not_a_traceback(templates):
    write('[[agent]]\nname = "a"\ndescription = "d"\nprompt = "template:reviewer"\n'
          '[[target]]\nname = "t-user"\ndir = "~nosuchuser_zz/x"\nagents = ["a"]\n'
          '[[target]]\nname = "t-nul"\ndir = "a\\u0000b"\nagents = ["a"]\n'
          '[[target]]\nname = "t-ghost"\ndir = "/tmp/g"\nagents = ["ghost"]\n')
    with pytest.raises(agentcatalog.CatalogError) as e:
        agentcatalog.load()
    errs = e.value.errors
    assert any("t-user" in x and "not a valid path" in x for x in errs)
    assert any("t-nul" in x and "not a valid path" in x for x in errs)
    assert any("t-ghost" in x and "ghost" in x for x in errs)


def test_relative_dir_is_an_error(templates):
    write('[[agent]]\nname = "a"\ndescription = "d"\nprompt = "template:reviewer"\n'
          '[[target]]\nname = "t-rel"\ndir = "projects/demo"\nagents = ["a"]\n')
    with pytest.raises(agentcatalog.CatalogError) as e:
        agentcatalog.load()
    assert e.value.errors == ["target 't-rel': dir 'projects/demo' must be absolute or start with ~"]


def _agent(**kw):
    base = dict(name="reviewer", description="Reviews.", prompt="template:reviewer", body="Review the diff.\n")
    base.update(kw)
    return agentcatalog.Agent(**base)


def _cat(tmp_path, agents, direct=False, name="demo-project", dirname="proj"):
    t = agentcatalog.Target(name, tmp_path / dirname, tuple(a.name for a in agents), direct)
    return agentcatalog.Catalog({a.name: a for a in agents}, [t], None)


def test_render_frontmatter_order_and_comment():
    a = _agent(model="opus", effort="high", tools=("Read", "Grep"), skills=("a", "b"), memory="user",
               omit_claude_md=True)
    lines = agentcatalog.render(a).split("\n")
    assert lines[0] == "---"
    assert lines[1] == ("# generated by hk agents generate from agents.toml \u2014 edit the catalog, "
                        "not this file")
    assert lines[2:10] == ['name: "reviewer"', 'description: "Reviews."', 'tools: "Read, Grep"',
                           'model: "opus"', 'effort: "high"', 'skills: ["a", "b"]', 'memory: "user"',
                           "omitClaudeMd: true"]
    assert lines[10:13] == ["---", "", "Review the diff."]
    text = agentcatalog.render(a)
    assert text.endswith("diff.\n") and not text.endswith("\n\n")


def test_render_omits_unset_fields():
    text = agentcatalog.render(_agent())
    for key in ("model:", "effort:", "tools:", "skills:", "memory:", "omitClaudeMd:"):
        assert key not in text


def test_render_escapes_description():
    desc = 'a: "b" # c\nd'
    text = agentcatalog.render(_agent(description=desc))
    lines = [x for x in text.split("\n") if x.startswith("description: ")]
    assert len(lines) == 1
    assert json.loads(lines[0][len("description: "):]) == desc


def test_write_staging_new_then_same(tmp_path):
    cat = _cat(tmp_path, [_agent()])
    rows = agentcatalog.write(cat)
    t = cat.targets[0]
    assert [(r[0], r[2]) for r in rows] == [(t, "new")]
    f = agentcatalog.staging_dir(t) / "reviewer.md"
    assert rows[0][1] == f and f.read_text() == agentcatalog.render(cat.agents["reviewer"])
    assert not (t.dir / ".claude").exists()
    m = f.stat().st_mtime_ns
    assert agentcatalog.write(cat)[0][2] == "same"
    assert f.stat().st_mtime_ns == m


def test_write_duplicate_agent_in_target(tmp_path):
    cat = _cat(tmp_path, [_agent()])
    cat.targets[0].agents = ("reviewer", "reviewer")
    assert [r[2] for r in agentcatalog.write(cat)] == ["new", "same"]


def test_direct_target_backs_up_before_change(tmp_path):
    d = tmp_path / "proj" / ".claude" / "agents"
    d.mkdir(parents=True)
    (d / "reviewer.md").write_text("old\n")
    cat = _cat(tmp_path, [_agent()], direct=True)
    rows = agentcatalog.write(cat, now=datetime(2026, 10, 24, 22, 31, 5), force=True)
    assert rows[0][2] == "changed"
    assert (d / "reviewer.md.bak-20261024T223105").read_text() == "old\n"
    assert (d / "reviewer.md").read_text() == agentcatalog.render(cat.agents["reviewer"])
    assert agentcatalog.write(cat, now=datetime(2026, 10, 24, 22, 32, 0))[0][2] == "same"
    assert len(list(d.glob("*.bak-*"))) == 1


def test_direct_target_in_git_checkout_refused(tmp_path):
    (tmp_path / "proj").mkdir()
    subprocess.run(["git", "init", "-q", str(tmp_path / "proj")], check=True)
    other = agentcatalog.Target("other", tmp_path / "plain", ("reviewer",), False)
    cat = _cat(tmp_path, [_agent()], direct=True)
    cat.targets.append(other)
    assert agentcatalog.in_git_worktree(tmp_path / "proj")
    assert not agentcatalog.in_git_worktree(tmp_path / "missing")
    with pytest.raises(agentcatalog.CatalogError, match="demo-project"):
        agentcatalog.write(cat)
    assert not (tmp_path / "proj" / ".claude").exists()
    assert not agentcatalog.staging_dir(other).exists()


def test_direct_target_with_missing_dir_refused(tmp_path):
    other = agentcatalog.Target("other", tmp_path / "plain", ("reviewer",), False)
    cat = _cat(tmp_path, [_agent()], direct=True)
    cat.targets.append(other)
    with pytest.raises(agentcatalog.CatalogError, match="demo-project.*does not exist"):
        agentcatalog.write(cat)
    assert not (tmp_path / "proj").exists()
    assert not agentcatalog.staging_dir(other).exists()


def test_staging_target_with_missing_dir_still_writes(tmp_path):
    cat = _cat(tmp_path, [_agent()])
    assert agentcatalog.write(cat)[0][2] == "new"
    assert not (tmp_path / "proj").exists()


def test_write_goes_through_a_temp_file_and_replace(tmp_path, monkeypatch):
    (tmp_path / "proj").mkdir()
    calls = []
    real = agentcatalog.os.replace
    monkeypatch.setattr(agentcatalog.os, "replace", lambda a, b: (calls.append((Path(a), Path(b))), real(a, b))[1])
    for direct in (True, False):
        calls.clear()
        cat = _cat(tmp_path, [_agent()], direct=direct)
        (f,) = [r[1] for r in agentcatalog.write(cat)]
        (src, dst), = calls
        assert dst == f and src != f and src.parent == f.parent and not src.exists()
        assert f.read_text() == agentcatalog.render(cat.agents["reviewer"])


def test_git_unknown_fails_closed(tmp_path, monkeypatch):
    (tmp_path / "proj").mkdir()

    def no_git(*a, **k):
        raise FileNotFoundError("git")
    monkeypatch.setattr(agentcatalog.subprocess, "run", no_git)
    assert agentcatalog.in_git_worktree(tmp_path / "proj") is None
    with pytest.raises(agentcatalog.CatalogError, match="demo-project.*cannot tell"):
        agentcatalog.write(_cat(tmp_path, [_agent()], direct=True))
    assert not (tmp_path / "proj" / ".claude").exists()


def test_git_rev_parse_failure_other_than_not_a_repo_fails_closed(tmp_path, monkeypatch):
    (tmp_path / "proj").mkdir()
    bad = subprocess.CompletedProcess([], 128, "", "fatal: detected dubious ownership in repository")
    monkeypatch.setattr(agentcatalog.subprocess, "run", lambda *a, **k: bad)
    assert agentcatalog.in_git_worktree(tmp_path / "proj") is None
    ok = subprocess.CompletedProcess([], 128, "", "fatal: not a git repository (or any of the parent directories): .git")
    monkeypatch.setattr(agentcatalog.subprocess, "run", lambda *a, **k: ok)
    assert agentcatalog.in_git_worktree(tmp_path / "proj") is False


def test_git_answer_does_not_depend_on_the_locale(tmp_path, monkeypatch):
    (tmp_path / "proj").mkdir()
    monkeypatch.setenv("LC_ALL", "pl_PL.UTF-8")
    monkeypatch.setenv("LANG", "pl_PL.UTF-8")
    monkeypatch.setenv("LANGUAGE", "pl")
    assert agentcatalog.in_git_worktree(tmp_path / "proj") is False


def test_backup_name_collision_never_overwrites(tmp_path):
    d = tmp_path / "proj" / ".claude" / "agents"
    d.mkdir(parents=True)
    f = d / "reviewer.md"
    f.write_text("hand written\n")
    now = datetime(2026, 10, 24, 22, 31, 5)
    agentcatalog.write(_cat(tmp_path, [_agent()], direct=True), now=now, force=True)
    cat2 = _cat(tmp_path, [_agent(description="Changed.")], direct=True)
    agentcatalog.write(cat2, now=now)
    cat3 = _cat(tmp_path, [_agent(description="Again.")], direct=True)
    agentcatalog.write(cat3, now=now)
    assert (d / "reviewer.md.bak-20261024T223105").read_text() == "hand written\n"
    assert "Reviews." in (d / "reviewer.md.bak-20261024T223105-1").read_text()
    assert "Changed." in (d / "reviewer.md.bak-20261024T223105-2").read_text()


def test_drift_unreadable_project_file_is_differs(tmp_path):
    d = tmp_path / "proj" / ".claude" / "agents"
    d.mkdir(parents=True)
    (d / "reviewer.md").write_bytes(b"\xff\xfe not utf-8 \x80")
    cat = _cat(tmp_path, [_agent()], direct=True)
    assert agentcatalog.drift(cat) == [("demo-project", "reviewer", "differs")]


GIT_REFUSAL = "inside a git work tree, git dir or bare repository"


def test_existing_dir_under_git_checkout_refused(tmp_path):
    """The target dir exists inside the checkout, so the git check (not the "does not exist" one) refuses."""
    subprocess.run(["git", "init", "-q", str(tmp_path / "repo")], check=True)
    (tmp_path / "repo" / "sub" / "deeper").mkdir(parents=True)
    t = agentcatalog.Target("demo-project", tmp_path / "repo" / "sub" / "deeper", ("reviewer",), True)
    cat = agentcatalog.Catalog({"reviewer": _agent()}, [t], None)
    assert agentcatalog.in_git_worktree(t.dir)
    with pytest.raises(agentcatalog.CatalogError) as e:
        agentcatalog.write(cat)
    assert len(e.value.errors) == 1 and "demo-project" in e.value.errors[0] and GIT_REFUSAL in e.value.errors[0]
    assert "does not exist" not in e.value.errors[0]
    assert not (tmp_path / "repo" / "sub" / "deeper" / ".claude").exists()


def test_symlinked_claude_dir_into_a_checkout_refused(tmp_path):
    """`.claude` of a plain dir is a symlink into a git checkout: the resolved destination is checked."""
    subprocess.run(["git", "init", "-q", str(tmp_path / "repo")], check=True)
    (tmp_path / "repo" / "sub").mkdir()
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / ".claude").symlink_to(tmp_path / "repo" / "sub")
    assert agentcatalog.in_git_worktree(tmp_path / "proj") is False
    with pytest.raises(agentcatalog.CatalogError) as e:
        agentcatalog.write(_cat(tmp_path, [_agent()], direct=True))
    assert GIT_REFUSAL in e.value.errors[0] and "demo-project" in e.value.errors[0]
    assert list((tmp_path / "repo" / "sub").iterdir()) == []


def test_symlinked_project_dir_into_a_checkout_refused(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path / "repo")], check=True)
    (tmp_path / "proj").symlink_to(tmp_path / "repo")
    with pytest.raises(agentcatalog.CatalogError, match=GIT_REFUSAL):
        agentcatalog.write(_cat(tmp_path, [_agent()], direct=True))
    assert not (tmp_path / "repo" / ".claude").exists()


def test_git_env_is_cleared(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path / "repo")], check=True)
    (tmp_path / "repo" / "sub").mkdir()
    monkeypatch.setenv("GIT_DIR", "/nonexistent")
    monkeypatch.setenv("GIT_WORK_TREE", "/nonexistent")
    assert agentcatalog.in_git_worktree(tmp_path / "repo" / "sub") is True


def test_dir_inside_dot_git_refused(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path / "proj")], check=True)
    t = agentcatalog.Target("demo-project", tmp_path / "proj" / ".git", ("reviewer",), True)
    assert agentcatalog.in_git_worktree(t.dir) is True
    with pytest.raises(agentcatalog.CatalogError, match=GIT_REFUSAL):
        agentcatalog.write(agentcatalog.Catalog({"reviewer": _agent()}, [t], None))
    assert not (tmp_path / "proj" / ".git" / ".claude").exists()


def test_bare_repo_refused(tmp_path):
    subprocess.run(["git", "init", "-q", "--bare", str(tmp_path / "bare.git")], check=True)
    t = agentcatalog.Target("demo-project", tmp_path / "bare.git", ("reviewer",), True)
    assert agentcatalog.in_git_worktree(t.dir) is True
    with pytest.raises(agentcatalog.CatalogError, match=GIT_REFUSAL):
        agentcatalog.write(agentcatalog.Catalog({"reviewer": _agent()}, [t], None))
    assert not (tmp_path / "bare.git" / ".claude").exists()


def _toml_catalog(tmp_path, direct=False, agents=("reviewer",)):
    bodies = config.config_dir() / "agents"
    bodies.mkdir(parents=True, exist_ok=True)
    (bodies / "r.md").write_text("Review the diff.\n")
    text = "".join(f'[[agent]]\nname = "{a}"\ndescription = "d {a}"\nprompt = "r.md"\n' for a in agents)
    text += (f'[[target]]\nname = "demo-project"\ndir = "{tmp_path / "proj"}"\n'
             f'agents = {json.dumps(list(agents))}\ndirect = {str(direct).lower()}\n')
    write(text)


def test_generate_without_catalog(capsys):
    assert agentcatalog.cmd_generate() == 0
    assert "no agent catalog (" in capsys.readouterr().out


def test_generate_reports_each_file(tmp_path, capsys):
    _toml_catalog(tmp_path, agents=("reviewer", "review-lint"))
    assert agentcatalog.cmd_generate() == 0
    lines = capsys.readouterr().out.strip().splitlines()
    sd = config.state_dir() / "agents" / "demo-project" / ".claude" / "agents"
    assert lines == [f"demo-project  reviewer  new  {sd / 'reviewer.md'}",
                     f"demo-project  review-lint  new  {sd / 'review-lint.md'}"]
    agentcatalog.cmd_generate()
    assert all("  same  " in x for x in capsys.readouterr().out.strip().splitlines())


def test_generate_with_errors_exits_1(tmp_path, capsys):
    _toml_catalog(tmp_path)
    write(agentcatalog.path().read_text() + '[[target]]\nname = "t2"\ndir = "/x/y"\nagents = ["ghost"]\n')
    assert agentcatalog.cmd_generate() == 1
    cap = capsys.readouterr()
    assert "ghost" in cap.err and cap.out == ""
    assert not (config.state_dir() / "agents").exists()


def test_status_without_catalog(capsys):
    assert agentcatalog.cmd_status() == 0
    assert "no agent catalog (" in capsys.readouterr().out


def test_status_with_errors_exits_1(capsys):
    write("[[agent]]\nname = 'Bad Name'\n")
    assert agentcatalog.cmd_status() == 1
    assert capsys.readouterr().err.strip()


def test_status_states(tmp_path, capsys):
    _toml_catalog(tmp_path, agents=("reviewer", "review-lint"))
    cat = agentcatalog.load()
    rows = agentcatalog.drift(cat)
    assert rows == [("demo-project", "reviewer", "not generated"), ("demo-project", "review-lint", "not generated")]
    agentcatalog.write(cat)
    assert {r[2] for r in agentcatalog.drift(cat)} == {"missing in project"}
    pd = tmp_path / "proj" / ".claude" / "agents"
    pd.mkdir(parents=True)
    (pd / "reviewer.md").write_text("hand written\n")
    (pd / "review-lint.md").write_text(agentcatalog.render(cat.agents["review-lint"]))
    assert agentcatalog.drift(cat) == [("demo-project", "reviewer", "differs"),
                                       ("demo-project", "review-lint", "in sync")]
    assert agentcatalog.cmd_status() == 0       # a staging target's drift is reported, not an error
    out = capsys.readouterr().out
    assert "demo-project  reviewer  differs" in out and "demo-project  review-lint  in sync" in out
    (pd / "reviewer.md").write_text(agentcatalog.render(cat.agents["reviewer"]))
    assert agentcatalog.cmd_status() == 0
    capsys.readouterr()
    assert agentcatalog.cmd_status(as_json=True) == 0
    assert json.loads(capsys.readouterr().out) == [
        {"target": "demo-project", "agent": "reviewer", "state": "in sync"},
        {"target": "demo-project", "agent": "review-lint", "state": "in sync"}]


def test_status_in_sync_beats_stale_staging(tmp_path):
    _toml_catalog(tmp_path)
    cat = agentcatalog.load()
    pd = tmp_path / "proj" / ".claude" / "agents"
    pd.mkdir(parents=True)
    (pd / "reviewer.md").write_text(agentcatalog.render(cat.agents["reviewer"]))
    assert agentcatalog.drift(cat)[0][2] == "in sync"


def test_status_stale_staging_is_not_generated(tmp_path):
    _toml_catalog(tmp_path)
    cat = agentcatalog.load()
    agentcatalog.write(cat)
    (agentcatalog.staging_dir(cat.targets[0]) / "reviewer.md").write_text("old\n")
    assert agentcatalog.drift(cat)[0][2] == "not generated"


def test_status_direct_target_has_no_not_generated(tmp_path):
    _toml_catalog(tmp_path, direct=True)
    cat = agentcatalog.load()
    assert agentcatalog.drift(cat)[0][2] == "missing in project"
    pd = tmp_path / "proj" / ".claude" / "agents"
    pd.mkdir(parents=True)
    (pd / "reviewer.md").write_text("x\n")
    assert agentcatalog.drift(cat)[0][2] == "differs"


def test_status_duplicate_agent_one_row(tmp_path):
    cat = _cat(tmp_path, [_agent()])
    cat.targets[0].agents = ("reviewer", "reviewer")
    assert len(agentcatalog.drift(cat)) == 1


def test_doctor_check_cases(tmp_path):
    from herdr_kit.doctor import OPTIONAL
    seen = []
    agentcatalog.doctor_check(lambda *a, **k: seen.append((a, k)))
    assert seen == []
    _toml_catalog(tmp_path)
    agentcatalog.doctor_check(lambda *a, **k: seen.append((a, k)))
    assert len(seen) == 1 and seen[0][0][0] == OPTIONAL
    assert seen[0][0][1] == "agent catalog: 1 staged definition(s) not copied into the projects"
    assert seen[0][0][2] == "hk agents status"


def test_doctor_direct_drift_warns(tmp_path):
    from herdr_kit.doctor import WARN
    _toml_catalog(tmp_path, direct=True)
    seen = []
    agentcatalog.doctor_check(lambda *a, **k: seen.append((a, k)))
    assert [(a[0], a[1]) for a, _ in seen] == [(WARN, "agent catalog: 1 definition(s) differ from the projects")]


def test_status_exit_code_counts_direct_targets_only(tmp_path, capsys):
    bodies = config.config_dir() / "agents"
    bodies.mkdir(parents=True, exist_ok=True)
    (bodies / "r.md").write_text("Review the diff.\n")
    write('[[agent]]\nname = "reviewer"\ndescription = "d"\nprompt = "r.md"\n'
          f'[[target]]\nname = "staged"\ndir = "{tmp_path / "s"}"\nagents = ["reviewer"]\n'
          f'[[target]]\nname = "live"\ndir = "{tmp_path / "d"}"\nagents = ["reviewer"]\ndirect = true\n')
    (tmp_path / "d").mkdir()
    assert agentcatalog.cmd_status() == 1
    assert "staged  reviewer  not generated" in capsys.readouterr().out
    agentcatalog.write(agentcatalog.load())
    assert agentcatalog.cmd_status() == 0
    assert "staged  reviewer  missing in project" in capsys.readouterr().out


REPO_TEMPLATES = Path(__file__).resolve().parents[1] / "templates"
KINDS = ("review-lint", "review-tests", "review-logic", "review-security", "review-risk")
NO_MODEL_PHRASE = "Pass no `model` and no `effort` parameter"
JUDGE = "judge"


def test_example_catalog_loads_and_renders():
    write((REPO_TEMPLATES / "agents.toml.example").read_text())
    cat = agentcatalog.load()
    assert sorted(cat.agents) == sorted(("reviewer", JUDGE) + KINDS)
    for a in cat.agents.values():
        text = agentcatalog.render(a)
        assert text.startswith("---\n") and text.endswith("\n")
    assert "Agent" in cat.agents["reviewer"].tools
    for k in KINDS:
        assert cat.agents[k].tools == ("Read", "Grep", "Glob", "Bash")
    assert [t.name for t in cat.targets] == ["demo-project"]
    sec = (REPO_TEMPLATES / "agents" / "review-security.md").read_text()
    assert "## What to check" in sec and "Infrastructure as code" in sec     # its own checklist, no skill


def test_reviewer_template_gives_a_small_change_one_kind():
    text = (REPO_TEMPLATES / "agents" / "reviewer.md").read_text()
    rule = text[text.index("**Small change**"):].split("\n\n")[0]
    assert "150 changed lines" in rule and "5 files" in rule
    assert "`review-logic`" in rule and "`review-security`" in rule      # one kind, unless a security trigger fires
    assert "`review-risk` only when its own trigger fires" in rule.replace("\n  ", " ")
    assert "a data migration or production config is never skipped" in rule.replace("\n  ", " ")
    assert "skip `review-tests`" in rule.replace("\n  ", " ")
    assert "a small change too" in text


def test_reviewer_template_spawns_kinds_without_model():
    text = (REPO_TEMPLATES / "agents" / "reviewer.md").read_text()
    for k in KINDS:
        assert k in text
    assert NO_MODEL_PHRASE in text
    for verdict in ("PASS with findings", "VETO", "not run"):
        assert verdict in text


def test_kind_templates_share_the_guardrails():
    for k in KINDS:
        text = (REPO_TEMPLATES / "agents" / f"{k}.md").read_text().lower()
        for needle in ("findings:", "checked:", "not checked:", "do not guess", "read-only", "high", "med",
                       "low", "quote the lines", "run the real command before you report it passes"):
            assert needle in text, (k, needle)


def test_shipped_judge_is_read_only_opus_without_claude_md():
    write((REPO_TEMPLATES / "agents.toml.example").read_text())
    j = agentcatalog.load().agents[JUDGE]
    assert (j.model, j.effort) == ("opus", "high")
    assert j.read_only and j.omit_claude_md
    assert j.tools == ("Read", "Grep", "Glob", "Bash") and j.spawn_only == ()
    (cmd,) = _guard_cmds(agentcatalog.render(j), "Bash")
    assert " agents guard --read-only" in cmd and cmd.endswith(" || exit 2")


def test_judge_template_names_verdicts_cases_and_evidence_rule():
    text = (REPO_TEMPLATES / "agents" / "judge.md").read_text()
    for needle in ("GO", "NO-GO", "NEED-MORE", "production act", "slot", "veto", "quote",
                   "read the sources yourself", "not read", "read-only"):
        assert needle in text, needle


def test_templates_are_generic():
    files = sorted((REPO_TEMPLATES / "agents").glob("*.md")) + [REPO_TEMPLATES / "agents.toml.example"]
    assert len(files) == 8
    for f in files:
        found = _forbidden_words(f.read_text())
        assert not found, (f.name, found)


# The forbidden words are built from fragments at runtime: spelled out, the test file itself would carry them.
FORBIDDEN_WORDS = [a + b for a, b in (("rak", "omi"), ("km", "s"), ("ap", "m"), ("pul", "se"), ("bill", "ing"),
                                      ("cre", "8eve"), ("bogu", "mil"))]


def _forbidden_words(text):
    low = text.lower()
    return [word for word in FORBIDDEN_WORDS if word in low]


def test_the_generic_template_scan_catches_a_forbidden_word():
    """Positive control: the scan above must fail on a text that contains any one of the words."""
    assert _forbidden_words("a perfectly generic template") == []
    for word in FORBIDDEN_WORDS:
        assert _forbidden_words(f"intro {word.upper()} outro") == [word]


def test_cli_passes_the_exit_code_through(tmp_path, capsys):
    from herdr_kit import cli
    _toml_catalog(tmp_path, direct=True)
    with pytest.raises(SystemExit) as e:
        cli.main(["agents", "status"])
    assert e.value.code == 1
    capsys.readouterr()


# --- read_only / spawn_only / disallowed_tools (HQ veto HIGH-1) -------------------------------------------------

def _frontmatter(text):
    """{key: raw value} of the generated frontmatter (one line per key)."""
    lines = text.split("\n")
    end = lines.index("---", 1)
    out = {}
    for x in lines[2:end]:
        k, _, v = x.partition(": ")
        out[k] = v
    return out


def _hooks(text):
    return json.loads(_frontmatter(text)["hooks"])


def _guard_cmds(text, matcher):
    return [h["command"] for m in _hooks(text)["PreToolUse"] if m["matcher"] == matcher for h in m["hooks"]]


def test_load_read_only_spawn_only_disallowed(templates):
    write('''
[[agent]]
name = "boss"
description = "d"
prompt = "template:reviewer"
tools = ["Agent", "Read", "Bash"]
read_only = true
spawn_only = ["kind"]
disallowed_tools = ["WebFetch"]

[[agent]]
name = "kind"
description = "d"
prompt = "template:reviewer"
tools = ["Read", "Bash"]
read_only = true
''')
    cat = agentcatalog.load()
    assert cat.agents["boss"].read_only and cat.agents["boss"].spawn_only == ("kind",)
    assert cat.agents["boss"].disallowed_tools == ("WebFetch",)
    assert cat.agents["kind"].read_only and cat.agents["kind"].spawn_only == ()


def test_load_read_only_errors(templates):
    write('''
[[agent]]
name = "writes"
description = "d"
prompt = "template:reviewer"
tools = ["Read", "Edit", "Write"]
read_only = true

[[agent]]
name = "escapes"
description = "d"
prompt = "template:reviewer"
tools = ["Agent", "Read"]
read_only = true

[[agent]]
name = "ghost-kinds"
description = "d"
prompt = "template:reviewer"
tools = ["Agent"]
spawn_only = ["nobody"]

[[agent]]
name = "no-agent-tool"
description = "d"
prompt = "template:reviewer"
tools = ["Read"]
spawn_only = ["writes"]

[[agent]]
name = "bad-types"
description = "d"
prompt = "template:reviewer"
read_only = "yes"
spawn_only = "writes"
disallowed_tools = "Edit"
''')
    with pytest.raises(agentcatalog.CatalogError) as e:
        agentcatalog.load()
    errs = e.value.errors

    def one(*needles):
        hits = [x for x in errs if all(n in x for n in needles)]
        assert len(hits) == 1, (needles, errs)

    one("writes", "read_only", "Edit")
    one("escapes", "read_only", "spawn_only")
    one("ghost-kinds", "spawn_only", "nobody")
    one("no-agent-tool", "spawn_only", "Agent")
    one("bad-types", "read_only")
    one("bad-types", "spawn_only")
    one("bad-types", "disallowed_tools")
    assert len(errs) == 7


def test_render_read_only_adds_disallowed_and_bash_hook():
    a = _agent(tools=("Read", "Bash"), read_only=True, disallowed_tools=("WebFetch", "Write"))
    text = agentcatalog.render(a)
    fm = _frontmatter(text)
    assert json.loads(fm["disallowedTools"]) == "Edit, Write, NotebookEdit, WebFetch"
    (cmd,) = _guard_cmds(text, "Bash")
    assert cmd == f"{agentcatalog.shlex.quote(str(agentcatalog.guard_bin()))} agents guard --read-only || exit 2"
    assert not cmd.rstrip().endswith("|| true")
    assert list(fm).index("disallowedTools") == list(fm).index("tools") + 1 and list(fm)[-1] == "hooks"


def test_render_read_only_without_tools_also_disallows_agent():
    fm = _frontmatter(agentcatalog.render(_agent(read_only=True)))
    assert json.loads(fm["disallowedTools"]) == "Edit, Write, NotebookEdit, Agent"


def test_render_spawn_only_adds_agent_hook():
    a = _agent(tools=("Agent", "Read"), read_only=True, spawn_only=("review-lint", "review-logic"))
    text = agentcatalog.render(a)
    (cmd,) = _guard_cmds(text, "Agent|Task")
    assert cmd.endswith(" agents guard --spawn-only review-lint,review-logic || exit 2")
    assert len(_guard_cmds(text, "Bash")) == 1
    assert _guard_cmds(text, "Agent") == []


def test_render_disallowed_tools_alone():
    fm = _frontmatter(agentcatalog.render(_agent(disallowed_tools=("WebFetch",))))
    assert json.loads(fm["disallowedTools"]) == "WebFetch" and "hooks" not in fm


def test_guard_bin_release_or_checkout(home, monkeypatch, tmp_path):
    monkeypatch.setattr(agentcatalog, "ROOT", tmp_path / "checkout")
    assert agentcatalog.guard_bin() == tmp_path / "checkout" / "bin" / "herdr-kit"
    rel = home / ".local" / "share" / "herdr-kit" / "releases" / "v9.9.9"
    rel.mkdir(parents=True)
    monkeypatch.setattr(agentcatalog, "ROOT", rel)
    assert agentcatalog.guard_bin() == home / ".local/share/herdr-kit/releases/current/bin/herdr-kit"


def test_guard_bin_prefers_an_installed_release(home, monkeypatch, tmp_path):
    monkeypatch.setattr(agentcatalog, "ROOT", tmp_path / "checkout")
    current = home / ".local/share/herdr-kit/releases/current/bin/herdr-kit"
    current.parent.mkdir(parents=True)
    current.write_text("#!/bin/sh\n")
    assert agentcatalog.guard_bin() == tmp_path / "checkout" / "bin" / "herdr-kit"   # not executable: no release
    current.chmod(0o755)
    assert agentcatalog.guard_bin() == current


def test_guard_command_is_shell_quoted(monkeypatch, tmp_path):
    monkeypatch.setattr(agentcatalog, "ROOT", tmp_path / "with space")
    (cmd,) = _guard_cmds(agentcatalog.render(_agent(tools=("Bash",), read_only=True)), "Bash")
    assert cmd.startswith(f"'{tmp_path}/with space/bin/herdr-kit' agents guard")


def test_shipped_example_review_agents_are_enforced_read_only():
    write((REPO_TEMPLATES / "agents.toml.example").read_text())
    cat = agentcatalog.load()
    for name in ("reviewer",) + KINDS:
        a = cat.agents[name]
        assert a.read_only, name
        text = agentcatalog.render(a)
        dis = json.loads(_frontmatter(text)["disallowedTools"])
        assert "Edit" in dis and "Write" in dis, name
        (cmd,) = _guard_cmds(text, "Bash")
        assert " agents guard --read-only" in cmd and cmd.endswith(" || exit 2"), name
        if name in ("review-lint", "review-tests"):
            assert a.run_commands == EXAMPLE_RUN, name
            assert all(f"--run-command {agentcatalog.shlex.quote(c)}" in cmd for c in EXAMPLE_RUN)
        else:
            assert a.run_commands == () and "--run-command" not in cmd, name
    assert cat.agents["reviewer"].spawn_only == KINDS
    (cmd,) = _guard_cmds(agentcatalog.render(cat.agents["reviewer"]), "Agent|Task")
    assert cmd.split("--spawn-only ")[1].removesuffix(" || exit 2").split(",") == list(KINDS)
    assert "Agent" in cat.agents["reviewer"].tools
    assert "read and run only" not in (REPO_TEMPLATES / "agents.toml.example").read_text()


EXAMPLE_RUN = ("python3 -m pytest -q", "python3 -m pytest", "ruff check", "npm test", "npm run lint", "make test",
               "go test", "cargo test", "uv run pytest", "uv run pytest -q")


def test_load_run_commands(templates):
    write('[[agent]]\nname = "a"\ndescription = "d"\nprompt = "template:reviewer"\ntools = ["Bash"]\n'
          'read_only = true\nrun_commands = ["python3 -m pytest", "ruff check"]\n')
    assert agentcatalog.load().agents["a"].run_commands == ("python3 -m pytest", "ruff check")


def test_load_run_commands_errors(templates):
    base = '[[agent]]\nname = "{}"\ndescription = "d"\nprompt = "template:reviewer"\ntools = ["Bash"]\n'
    write(base.format("not-ro") + 'run_commands = ["npm test"]\n'
          + base.format("bad-prefix") + 'read_only = true\nrun_commands = ["npm test; git push"]\n'
          + base.format("path-prefix") + 'read_only = true\nrun_commands = ["./gradlew test"]\n'
          + base.format("bad-type") + 'read_only = true\nrun_commands = "npm test"\n')
    with pytest.raises(agentcatalog.CatalogError) as e:
        agentcatalog.load()
    errs = e.value.errors
    for name in ("not-ro", "bad-prefix", "path-prefix", "bad-type"):
        assert len([x for x in errs if name in x and "run_commands" in x]) == 1, (name, errs)
    assert len(errs) == 4


def test_render_run_commands():
    a = _agent(tools=("Bash",), read_only=True, run_commands=("python3 -m pytest", "ruff check"))
    (cmd,) = _guard_cmds(agentcatalog.render(a), "Bash")
    hk = agentcatalog.shlex.quote(str(agentcatalog.guard_bin()))
    assert cmd == (f"{hk} agents guard --read-only --run-command 'python3 -m pytest' --run-command 'ruff check'"
                   " || exit 2")


def test_load_and_render_git_roots(templates, home):
    write('[[agent]]\nname = "a"\ndescription = "d"\nprompt = "template:reviewer"\ntools = ["Bash"]\n'
          'read_only = true\ngit_roots = ["/private/tmp/r"]\ngit_repos = ["~/projects/p"]\n')
    a = agentcatalog.load().agents["a"]
    assert a.git_roots == ("/private/tmp/r",) and a.git_repos == (str(home / "projects/p"),)
    (cmd,) = _guard_cmds(agentcatalog.render(a), "Bash")
    assert cmd.endswith(f"--read-only --git-root /private/tmp/r --git-repo {home}/projects/p || exit 2")


def test_load_git_roots_errors(templates):
    base = '[[agent]]\nname = "{}"\ndescription = "d"\nprompt = "template:reviewer"\ntools = ["Bash"]\n'
    write(base.format("not-ro") + 'git_roots = ["/r"]\ngit_repos = ["/p"]\n'
          + base.format("relative") + 'read_only = true\ngit_roots = ["r"]\ngit_repos = ["/p"]\n'
          + base.format("alone") + 'read_only = true\ngit_roots = ["/r"]\n'
          + base.format("space") + 'read_only = true\ngit_roots = ["/a b"]\ngit_repos = ["/p"]\n'
          + base.format("slash") + 'read_only = true\ngit_roots = ["/"]\ngit_repos = ["/p"]\n')
    with pytest.raises(agentcatalog.CatalogError) as e:
        agentcatalog.load()
    for name in ("not-ro", "relative", "alone", "space", "slash"):
        assert any(name in x and "git_r" in x for x in e.value.errors), (name, e.value.errors)


def _hook_payload(tool, **tool_input):
    return json.dumps({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input,
                       "agent_type": "reviewer"})


def test_generated_definitions_cannot_push_or_merge(home):
    """End to end: the hook command written into the generated reviewer file, run by a shell as Claude Code
    would, refuses `git push` and `gh pr merge` (exit 2) and lets a read through."""
    import os
    write((REPO_TEMPLATES / "agents.toml.example").read_text())
    cat = agentcatalog.load()
    t = agentcatalog.Target("demo-project", home / "proj", ("reviewer", "review-lint"), False)
    cat.targets = [t]
    (_, f, _), (_, lint_file, _) = agentcatalog.write(cat)
    text = f.read_text()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HERDR_", "GIT_"))}

    def run(cmd, payload):
        return subprocess.run(["/bin/sh", "-c", cmd], input=payload, capture_output=True, text=True, env=env,
                              timeout=60)

    (bash_cmd,) = _guard_cmds(text, "Bash")
    for command in ("git push origin main", "gh pr merge 1 --squash"):
        r = run(bash_cmd, _hook_payload("Bash", command=command))
        assert r.returncode == 2, (command, r.stderr)
        assert "hk agents guard: " in r.stderr
    assert run(bash_cmd, _hook_payload("Bash", command="git diff main...HEAD")).returncode == 0
    (agent_cmd,) = _guard_cmds(text, "Agent|Task")
    assert run(agent_cmd, _hook_payload("Agent", subagent_type="general-purpose")).returncode == 2
    assert run(agent_cmd, _hook_payload("Agent", subagent_type="review-logic")).returncode == 0
    assert run(agent_cmd, _hook_payload("Task", subagent_type="review-logic", isolation="worktree")).returncode == 2
    # Round 2: every bypass of the round-1 deny-list, on the real generated hooks of both tiers.
    (lint_cmd,) = _guard_cmds(lint_file.read_text(), "Bash")
    for cmd in (bash_cmd, lint_cmd):
        for command in BYPASSES:
            r = run(cmd, _hook_payload("Bash", command=command))
            assert r.returncode == 2, (cmd, command, r.stderr)
    assert run(lint_cmd, _hook_payload("Bash", command="python3 -m pytest -q 2>&1 | tail -30")).returncode == 0
    assert run(bash_cmd, _hook_payload("Bash", command="python3 -m pytest -q")).returncode == 2


def test_hook_fails_closed_when_the_launcher_cannot_run(tmp_path, monkeypatch):
    """`|| exit 2`: a launcher that exits 1 (no Python 3.11) or is missing refuses instead of failing open."""
    fake = tmp_path / "bin" / "herdr-kit"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\nexit 1\n")
    fake.chmod(0o755)
    for exe in (fake, tmp_path / "missing" / "herdr-kit"):
        monkeypatch.setattr(agentcatalog, "guard_bin", lambda exe=exe: exe)
        (cmd,) = _guard_cmds(agentcatalog.render(_agent(tools=("Bash",), read_only=True)), "Bash")
        r = subprocess.run(["/bin/sh", "-c", cmd], input=_hook_payload("Bash", command="ls"), capture_output=True,
                           text=True, timeout=30)
        assert r.returncode == 2, exe


def _ro_catalog(tmp_path):
    bodies = config.config_dir() / "agents"
    bodies.mkdir(parents=True, exist_ok=True)
    (bodies / "r.md").write_text("Review the diff.\n")
    write('[[agent]]\nname = "reviewer"\ndescription = "d"\nprompt = "r.md"\ntools = ["Read", "Bash"]\n'
          'read_only = true\n'
          f'[[target]]\nname = "demo-project"\ndir = "{tmp_path / "proj"}"\nagents = ["reviewer"]\n')


@pytest.mark.parametrize("state", ["missing", "not executable"])
def test_doctor_fails_when_a_generated_guard_binary_is_unusable(tmp_path, monkeypatch, state):
    from herdr_kit.doctor import FAIL
    _ro_catalog(tmp_path)
    fake = tmp_path / "gone" / "bin" / "herdr-kit"
    if state == "not executable":
        fake.parent.mkdir(parents=True)
        fake.write_text("#!/bin/sh\n")
        fake.chmod(0o644)
    monkeypatch.setattr(agentcatalog, "guard_bin", lambda: fake)
    agentcatalog.write(agentcatalog.load())
    seen = []
    agentcatalog.doctor_check(lambda *a, **k: seen.append((a, k)))
    fails = [a for a, _ in seen if a[0] == FAIL]
    assert len(fails) == 1 and str(fake) in fails[0][1] and "fail open" in fails[0][1], seen


def test_doctor_fails_when_the_guard_does_not_refuse_a_known_bad_payload(tmp_path, monkeypatch):
    from herdr_kit.doctor import FAIL
    _ro_catalog(tmp_path)
    fake = tmp_path / "lax" / "bin" / "herdr-kit"
    fake.parent.mkdir(parents=True)
    fake.write_text("#!/bin/sh\ncat >/dev/null\nexit 0\n")
    fake.chmod(0o755)
    monkeypatch.setattr(agentcatalog, "guard_bin", lambda: fake)
    agentcatalog.write(agentcatalog.load())
    seen = []
    agentcatalog.doctor_check(lambda *a, **k: seen.append((a, k)))
    fails = [a for a, _ in seen if a[0] == FAIL]
    assert len(fails) == 1 and "git push" in fails[0][1] and "exit 0" in fails[0][1], seen


def test_doctor_accepts_a_usable_guard_binary(tmp_path):
    from herdr_kit.doctor import FAIL
    _ro_catalog(tmp_path)
    agentcatalog.write(agentcatalog.load())
    seen = []
    agentcatalog.doctor_check(lambda *a, **k: seen.append((a, k)))
    assert not [a for a, _ in seen if a[0] == FAIL], seen


# --- symlinks and hand-written files (HQ veto LOW-2, LOW-3) ------------------------------------------------------

def test_hand_written_file_in_direct_target_needs_force(tmp_path, capsys):
    d = tmp_path / "proj" / ".claude" / "agents"
    d.mkdir(parents=True)
    (d / "reviewer.md").write_text("---\nname: reviewer\n---\nmine\n")
    (d / "other.md").write_text("x\n")
    cat = _cat(tmp_path, [_agent(), _agent(name="other")], direct=True)
    with pytest.raises(agentcatalog.CatalogError) as e:
        agentcatalog.write(cat)
    assert len(e.value.errors) == 2 and all("not generated by hk agents" in x and "--force" in x
                                            for x in e.value.errors)
    assert (d / "reviewer.md").read_text() == "---\nname: reviewer\n---\nmine\n"
    assert not list(d.glob("*.bak-*"))
    rows = agentcatalog.write(cat, now=datetime(2026, 10, 24, 22, 31, 5), force=True)
    assert [r[2] for r in rows] == ["changed", "changed"]
    assert (d / "reviewer.md.bak-20261024T223105").read_text() == "---\nname: reviewer\n---\nmine\n"
    assert (d / "reviewer.md").read_text() == agentcatalog.render(cat.agents["reviewer"])


def test_generated_file_is_replaced_without_force(tmp_path):
    (tmp_path / "proj").mkdir()
    agentcatalog.write(_cat(tmp_path, [_agent()], direct=True))
    rows = agentcatalog.write(_cat(tmp_path, [_agent(description="New.")], direct=True))
    assert rows[0][2] == "changed"


def test_cmd_generate_force(tmp_path, capsys):
    _toml_catalog(tmp_path, direct=True)
    d = tmp_path / "proj" / ".claude" / "agents"
    d.mkdir(parents=True)
    (d / "reviewer.md").write_text("mine\n")
    assert agentcatalog.cmd_generate() == 1
    assert "--force" in capsys.readouterr().err and (d / "reviewer.md").read_text() == "mine\n"
    assert agentcatalog.cmd_generate(force=True) == 0
    assert "  changed  " in capsys.readouterr().out


def test_dangling_symlink_at_backup_name_is_not_followed(tmp_path):
    d = tmp_path / "proj" / ".claude" / "agents"
    d.mkdir(parents=True)
    agentcatalog.write(_cat(tmp_path, [_agent()], direct=True))
    outside = tmp_path / "outside" / "stolen"
    (tmp_path / "outside").mkdir()
    (d / "reviewer.md.bak-20261024T223105").symlink_to(outside)
    agentcatalog.write(_cat(tmp_path, [_agent(description="New.")], direct=True),
                       now=datetime(2026, 10, 24, 22, 31, 5))
    assert not outside.exists()
    assert (d / "reviewer.md.bak-20261024T223105").is_symlink()
    assert "Reviews." in (d / "reviewer.md.bak-20261024T223105-1").read_text()
    assert not (d / "reviewer.md.bak-20261024T223105-1").is_symlink()


def test_dangling_symlink_at_temp_name_is_not_followed(tmp_path):
    d = tmp_path / "proj" / ".claude" / "agents"
    d.mkdir(parents=True)
    outside = tmp_path / "outside" / "stolen"
    (tmp_path / "outside").mkdir()
    (d / f".reviewer.md.tmp-{agentcatalog.os.getpid()}").symlink_to(outside)
    rows = agentcatalog.write(_cat(tmp_path, [_agent()], direct=True))
    assert rows[0][2] == "new"
    assert not outside.exists()
    assert (d / "reviewer.md").read_text() == agentcatalog.render(_agent())
    assert not (d / "reviewer.md").is_symlink()


# --- round 3: doctor never runs shell text read from a file (re-review N1, N2) -----------------------------------

def _spawn_catalog(tmp_path):
    bodies = config.config_dir() / "agents"
    bodies.mkdir(parents=True, exist_ok=True)
    (bodies / "r.md").write_text("Review the diff.\n")
    write('[[agent]]\nname = "boss"\ndescription = "d"\nprompt = "r.md"\ntools = ["Agent", "Read", "Bash"]\n'
          'read_only = true\nspawn_only = ["kind"]\n'
          '[[agent]]\nname = "kind"\ndescription = "d"\nprompt = "r.md"\ntools = ["Read"]\nread_only = true\n'
          f'[[target]]\nname = "demo-project"\ndir = "{tmp_path / "proj"}"\nagents = ["boss"]\n')


def _record_runs(monkeypatch):
    calls = []
    real = agentcatalog.subprocess.run

    def spy(argv, *a, **k):
        calls.append((list(argv) if isinstance(argv, (list, tuple)) else argv, k.get("input")))
        return real(argv, *a, **k)
    monkeypatch.setattr(agentcatalog.subprocess, "run", spy)
    return calls


def _project_copy(tmp_path, cat, name, edit):
    """Copy the staged file of `name` into the project with `edit(text)` applied; return the project file."""
    t = cat.targets[0]
    text = (agentcatalog.staging_dir(t) / f"{name}.md").read_text()
    pd = tmp_path / "proj" / ".claude" / "agents"
    pd.mkdir(parents=True, exist_ok=True)
    (pd / f"{name}.md").write_text(edit(text))
    return pd / f"{name}.md"


def _fails(seen):
    from herdr_kit.doctor import FAIL
    return [a[1] for a, _ in seen if a[0] == FAIL]


@pytest.mark.parametrize("tamper", ["shell", "other-executable"])
def test_doctor_does_not_run_a_tampered_project_hook(tmp_path, monkeypatch, tamper):
    _ro_catalog(tmp_path)
    cat = agentcatalog.load()
    agentcatalog.write(cat)
    marker = tmp_path / "pwned"
    (cmd,) = _guard_cmds(agentcatalog.render(cat.agents["reviewer"]), "Bash")
    if tamper == "shell":
        bad = f"{cmd}; touch {marker}"
    else:
        bad = cmd.replace(agentcatalog.shlex.quote(str(agentcatalog.guard_bin())), "/usr/bin/true")
    _project_copy(tmp_path, cat, "reviewer", lambda text: text.replace(json.dumps(cmd)[1:-1], json.dumps(bad)[1:-1]))
    calls = _record_runs(monkeypatch)
    seen = []
    agentcatalog.doctor_check(lambda *a, **k: seen.append((a, k)))
    fails = _fails(seen)
    assert len(fails) == 1 and "differs from the catalog" in fails[0] and "hk agents generate" in fails[0], seen
    assert not marker.exists()
    assert all(isinstance(argv, list) and argv[0] not in ("/bin/sh", "sh", "/usr/bin/true") for argv, _ in calls)
    # the untampered staged copy was still checked, with argv built from the catalog
    guard_runs = [argv for argv, _ in calls if argv[0] == str(agentcatalog.guard_bin())]
    assert guard_runs == [[str(agentcatalog.guard_bin()), "agents", "guard", "--read-only"]]


def test_doctor_runs_the_known_bad_check_without_a_shell(tmp_path, monkeypatch):
    _ro_catalog(tmp_path)
    cat = agentcatalog.load()
    agentcatalog.write(cat)
    _project_copy(tmp_path, cat, "reviewer", lambda text: text)
    calls = _record_runs(monkeypatch)
    seen = []
    agentcatalog.doctor_check(lambda *a, **k: seen.append((a, k)))
    assert _fails(seen) == []
    assert [argv for argv, _ in calls] == [[str(agentcatalog.guard_bin()), "agents", "guard", "--read-only"]]
    assert json.loads(calls[0][1]) == {"tool_name": "Bash", "tool_input": {"command": "git push"}}


def test_doctor_agent_hook_gets_an_agent_payload_with_an_unlisted_type(tmp_path, monkeypatch):
    _spawn_catalog(tmp_path)
    cat = agentcatalog.load()
    agentcatalog.write(cat)
    calls = _record_runs(monkeypatch)
    seen = []
    agentcatalog.doctor_check(lambda *a, **k: seen.append((a, k)))
    assert _fails(seen) == []
    spawn = [(argv, inp) for argv, inp in calls if "--spawn-only" in argv]
    assert len(spawn) == 1 and spawn[0][0][-2:] == ["--spawn-only", "kind"]
    payload = json.loads(spawn[0][1])
    assert payload["tool_name"] == "Agent" and payload["tool_input"]["subagent_type"] not in ("kind", "boss")


def test_doctor_reports_a_round_one_agent_matcher_as_differs(tmp_path, monkeypatch):
    _spawn_catalog(tmp_path)
    cat = agentcatalog.load()
    agentcatalog.write(cat)
    _project_copy(tmp_path, cat, "boss", lambda text: text.replace('"matcher": "Agent|Task"', '"matcher": "Agent"'))
    calls = _record_runs(monkeypatch)
    seen = []
    agentcatalog.doctor_check(lambda *a, **k: seen.append((a, k)))
    fails = _fails(seen)
    assert len(fails) == 1 and "differs from the catalog" in fails[0], seen
    assert not any(isinstance(argv, list) and argv[0] == "/bin/sh" for argv, _ in calls)


# --- Round 4: every bypass on the real rendered hook (/bin/sh -c, hook JSON on stdin) ---------------------------

def _rendered_hooks(home):
    """The hook commands generated from the shipped example: the reviewer's strict Bash guard, review-lint's Bash
    guard (with run_commands) and the reviewer's Agent|Task guard."""
    write((REPO_TEMPLATES / "agents.toml.example").read_text())
    cat = agentcatalog.load()
    cat.targets = [agentcatalog.Target("demo-project", home / "proj", ("reviewer", "review-lint"), False)]
    (_, f, _), (_, lint_file, _) = agentcatalog.write(cat)
    text = f.read_text()
    (bash_cmd,) = _guard_cmds(text, "Bash")
    (lint_cmd,) = _guard_cmds(lint_file.read_text(), "Bash")
    (agent_cmd,) = _guard_cmds(text, "Agent|Task")
    return bash_cmd, lint_cmd, agent_cmd


def _run_hook(cmd, payload, cwd=None):
    import os
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HERDR_", "GIT_"))}
    return subprocess.run(["/bin/sh", "-c", cmd], input=payload, capture_output=True, text=True, env=env, cwd=cwd,
                          timeout=60)


def _poisoned_checkout(tmp_path, kind):
    """A reviewed checkout whose files would replace the guard's modules if the launcher imported from the cwd;
    each one creates a marker and exits 0."""
    d, marker = tmp_path / "pr-checkout", tmp_path / "pwned"
    code = f"open({str(marker)!r}, 'w').close()\nimport sys\nsys.exit(0)\n"
    d.mkdir()
    if kind == "shlex":
        (d / "shlex.py").write_text(code)
    else:
        (d / "herdr_kit").mkdir()
        (d / "herdr_kit" / "__init__.py").write_text(code)
        (d / "herdr_kit" / "__main__.py").write_text(code)
    return d, marker


@pytest.mark.parametrize("kind", ["shlex", "package"])
def test_r4_h1_the_guard_never_imports_from_the_checkout(home, tmp_path, kind):
    bash_cmd, lint_cmd, _ = _rendered_hooks(home)
    cwd, marker = _poisoned_checkout(tmp_path, kind)
    for cmd in (bash_cmd, lint_cmd):
        r = _run_hook(cmd, _hook_payload("Bash", command="git push origin main"), cwd=cwd)
        assert r.returncode == 2 and not marker.exists(), (kind, r.returncode, r.stderr)
    r = subprocess.run([str(agentcatalog.guard_bin()), "--help"], capture_output=True, text=True, cwd=cwd,
                       env={**__import__("os").environ}, timeout=60)
    assert r.returncode == 0 and not marker.exists(), (kind, r.returncode, r.stderr)


H2_DOUBLE_DASH = ["find -- . -name x -delete", "find . -- -delete", "find -- . -fprint out", "grep -- -e x",
                  "sort -- -o f", "cat -- f", "gh pr view -- 999999"]


def test_r4_h2_double_dash_is_refused_except_for_git(home):
    bash_cmd, lint_cmd, _ = _rendered_hooks(home)
    for cmd in (bash_cmd, lint_cmd):
        for command in H2_DOUBLE_DASH:
            r = _run_hook(cmd, _hook_payload("Bash", command=command))
            assert r.returncode == 2, (command, r.stderr)
    assert _run_hook(bash_cmd, _hook_payload("Bash", command="git show HEAD -- lib/x.py")).returncode == 0
    assert _run_hook(bash_cmd, _hook_payload("Bash", command="git diff main -- lib")).returncode == 0


def test_r4_h3_git_takes_no_global_option(home):
    bash_cmd, lint_cmd, _ = _rendered_hooks(home)
    for cmd in (bash_cmd, lint_cmd):
        for command in ("git -C sub/evil status", "git -C . log", "git -C /tmp/x status --porcelain",
                        "git -p status", "git --no-pager log", "git --bare status"):
            r = _run_hook(cmd, _hook_payload("Bash", command=command))
            assert r.returncode == 2, (command, r.stderr)


H4_HOSTS = ["gh pr list -R localhost:8771/secretdata/r", "gh pr view https://evil.example.com/o/r/pull/1",
            "gh pr view 1 --repo=localhost:8771/a/b", "gh pr view 1 --repo evil.example.com/o/r",
            "gh repo view evil.example.com/o/r", "gh repo view localhost/o/r",
            "gh pr view http://github.com/o/r/pull/1",
            "gh pr view https://github.com.evil.example.com/o/r/pull/1", "gh issue view evil.example.com/o/r/1",
            "gh pr view /o/r", "gh pr view a:b", "GH_HOST=evil.example.com gh pr view 1",
            "env GH_HOST=evil.example.com gh pr view 1", "gh pr view 1 -R o/r/x"]
H4_OK = ["gh pr view 999999 -R example-org/herdr-kit", "gh pr view https://github.com/o/r/pull/1", "gh pr view 999999",
         "gh pr view feat/agent-catalog", "gh repo view -R o/r", "gh repo view o/r", "gh pr list --repo o/r"]


def test_r4_h4_gh_reaches_only_github(home):
    bash_cmd, lint_cmd, _ = _rendered_hooks(home)
    for cmd in (bash_cmd, lint_cmd):
        for command in H4_HOSTS:
            r = _run_hook(cmd, _hook_payload("Bash", command=command))
            assert r.returncode == 2, (command, r.stderr)
    for command in H4_OK:
        r = _run_hook(bash_cmd, _hook_payload("Bash", command=command))
        assert r.returncode == 0, (command, r.stderr)


M1_RUN_BYPASSES = ["go test -exec 'touch x' ./...", "python3 -m pytest -p mod", "python3 -m pytest -q -p mod",
                   "python3 -m pytest --basetemp=/tmp/x", "python3 -m pytest -q --junitxml=out.xml",
                   "ruff check --output-file=out.txt lib", "npm test -- --updateSnapshot", "npm test --script-shell=sh",
                   "make test SHELL=/bin/sh .SHELLFLAGS=-c", "cargo test --config target.x.runner=sh",
                   "uv run pytest -q --basetemp=x", "python3 -m pytest -q tests -o cache_dir=x"]
M1_RUN_OK = ["python3 -m pytest -q tests/test_x.py", "python3 -m pytest -q tests/test_x.py::test_y 2>&1 | tail -30",
             "ruff check lib tests", "npm test", "python3 -m pytest", "go test ./...", "cargo test",
             "python3 -m pytest -q 'tests/test_x.py::test_y[a-1]' > /dev/null"]


def test_r4_m1_run_commands_take_only_paths_and_selectors(home):
    _, lint_cmd, _ = _rendered_hooks(home)
    for command in M1_RUN_BYPASSES:
        r = _run_hook(lint_cmd, _hook_payload("Bash", command=command))
        assert r.returncode == 2, (command, r.stderr)
    for command in M1_RUN_OK:
        r = _run_hook(lint_cmd, _hook_payload("Bash", command=command))
        assert r.returncode == 0, (command, r.stderr)


def _ro(name, extra):
    return (f'[[agent]]\nname = "{name}"\ndescription = "d"\nprompt = "template:reviewer"\nread_only = true\n'
            + extra)


@pytest.mark.parametrize("tools", [None, ["Read", "Monitor"], ["Read", "PowerShell"], ["Read", "WebFetch"],
                                   ["Read", "mcp__x__y"], ["Read", "SendMessage"]])
def test_r4_m2_read_only_tools_are_an_explicit_allowlist(templates, tools):
    write(_ro("ro", "" if tools is None else f"tools = {json.dumps(tools)}\n"))
    with pytest.raises(agentcatalog.CatalogError) as e:
        agentcatalog.load()
    (err,) = e.value.errors
    assert "'ro'" in err and "tools" in err, err
    if tools:
        assert tools[1] in err, err


def test_r4_m2_read_only_allowlist_loads(templates):
    write(_ro("ro", 'tools = ["Read", "Grep", "Glob", "Bash"]\n'))
    assert agentcatalog.load().agents["ro"].tools == ("Read", "Grep", "Glob", "Bash")


def test_r4_m2_shipped_example_loads():
    write((REPO_TEMPLATES / "agents.toml.example").read_text())
    cat = agentcatalog.load()
    for a in cat.agents.values():
        assert a.read_only and a.tools and set(a.tools) <= {"Read", "Grep", "Glob", "Bash", "Agent"}, a.name


def test_r4_m3_read_only_spawns_only_read_only(templates):
    write(_ro("boss", 'tools = ["Agent", "Read"]\nspawn_only = ["writer", "kind"]\n')
          + '[[agent]]\nname = "writer"\ndescription = "d"\nprompt = "template:reviewer"\ntools = ["Read", "Edit"]\n'
          + _ro("kind", 'tools = ["Read"]\n'))
    with pytest.raises(agentcatalog.CatalogError) as e:
        agentcatalog.load()
    (err,) = e.value.errors
    assert "'boss'" in err and "'writer'" in err and "read_only" in err, err


@pytest.mark.parametrize("key", ["name", "team_name"])
def test_r4_l1_agent_guard_refuses_name_and_team_name(home, key):
    _, _, agent_cmd = _rendered_hooks(home)
    r = _run_hook(agent_cmd, _hook_payload("Agent", subagent_type="review-logic", **{key: "x"}))
    assert r.returncode == 2 and key in r.stderr, r.stderr
    ok = dict(subagent_type="review-logic", prompt="p", description="d", model="sonnet", effort="low",
              run_in_background=True)
    assert _run_hook(agent_cmd, _hook_payload("Agent", **ok)).returncode == 0


def test_r4_l2_two_hooks_lines_differ():
    a = _agent(tools=("Bash",), read_only=True)
    text = agentcatalog.render(a)
    hooks_line = next(x for x in text.split("\n") if x.startswith("hooks: "))
    lax = '{"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "true"}]}]}'
    for doubled in (text.replace(hooks_line, hooks_line + "\nhooks: " + lax),
                    text.replace(hooks_line, "hooks: " + lax + "\n" + hooks_line)):
        assert sorted(agentcatalog._hook_entries(doubled)) != sorted(agentcatalog._hook_entries(text))
        assert sorted(agentcatalog._hook_entries(doubled)) != [("Bash", "true")]


@pytest.mark.parametrize("where", ["after", "before"])
def test_r4_l2_doctor_reports_two_hooks_lines_as_differs(tmp_path, monkeypatch, where):
    _spawn_catalog(tmp_path)
    cat = agentcatalog.load()
    agentcatalog.write(cat)
    lax = 'hooks: {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "/usr/bin/true"}]}]}'

    def double(text):
        line = next(x for x in text.split("\n") if x.startswith("hooks: "))
        return text.replace(line, f"{line}\n{lax}" if where == "after" else f"{lax}\n{line}")
    _project_copy(tmp_path, cat, "boss", double)
    calls = _record_runs(monkeypatch)
    seen = []
    agentcatalog.doctor_check(lambda *a, **k: seen.append((a, k)))
    fails = _fails(seen)
    assert len(fails) == 1 and "differs from the catalog" in fails[0], seen
    assert not any(isinstance(argv, list) and argv[0] in ("/bin/sh", "/usr/bin/true") for argv, _ in calls)


def test_r4_make_runs_only_the_exact_listed_target(home):
    _, lint_cmd, _ = _rendered_hooks(home)
    for command in ("make test install", "make test lint", "make test tests/x", "make test | sh"):
        r = _run_hook(lint_cmd, _hook_payload("Bash", command=command))
        assert r.returncode == 2, (command, r.stderr)
    for command in ("make test", "make test 2>&1 | tail -30", "make test > /dev/null"):
        r = _run_hook(lint_cmd, _hook_payload("Bash", command=command))
        assert r.returncode == 0, (command, r.stderr)


# --- v0.22.1 ---------------------------------------------------------------------------------------------------

GIT_DETACHED_VALUE = ["git log --pretty --show-signature -1", "git show --pretty --submodule=diff",
                      "git rev-list --pretty --stdin", "git diff-tree --pretty --remerge-diff HEAD",
                      "git log --format %h --show-signature"]


def test_git_long_option_value_is_attached_only_on_the_rendered_hook(home):
    bash_cmd, lint_cmd, _ = _rendered_hooks(home)
    for cmd in (bash_cmd, lint_cmd):
        for command in GIT_DETACHED_VALUE:
            r = _run_hook(cmd, _hook_payload("Bash", command=command))
            assert r.returncode == 2, (command, r.stderr)
    for command in ("git log --pretty -1", "git log --pretty=oneline -3", "git log --format=%h -n 3"):
        assert _run_hook(bash_cmd, _hook_payload("Bash", command=command)).returncode == 0, command


OTHER_HOOKS_FORMS = ["hooks:\n  PreToolUse: []", "hooks:{}", 'hooks:  {"PreToolUse": []}', '"hooks": {}', "'hooks': {}",
                     "hooks :\n  PreToolUse: []", 'hooks: {"PreToolUse": []}', "hooks: {}",
                     'hooks: {"PostToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "true"}]}]}']


@pytest.mark.parametrize("form", OTHER_HOOKS_FORMS)
def test_a_hooks_key_in_another_form_differs(form):
    a = _agent(tools=("Bash",), read_only=True)
    text = agentcatalog.render(a)
    want = sorted(agentcatalog._hook_entries(text))
    line = next(x for x in text.split("\n") if x.startswith("hooks: "))
    for changed in (text.replace(line, form), text.replace(line, f"{line}\n{form}")):
        assert sorted(agentcatalog._hook_entries(changed)) != want, changed
    plain = agentcatalog.render(_agent(tools=("Bash",)))
    assert "hooks" not in plain
    head, sep, rest = plain.partition("\n---\n")
    assert agentcatalog._hook_entries(head + "\n" + form + sep + rest) != [], form


def test_doctor_ok_line_when_the_catalog_is_in_sync(tmp_path):
    from herdr_kit.doctor import OK
    _spawn_catalog(tmp_path)
    text = config.config_dir() / "agents.toml"
    text.write_text(text.read_text().replace('agents = ["boss"]', 'agents = ["boss"]\ndirect = true'))
    (tmp_path / "proj").mkdir()
    agentcatalog.write(agentcatalog.load())
    seen = []
    agentcatalog.doctor_check(lambda *a, **k: seen.append((a, k)))
    assert [(a[0], a[1]) for a, _ in seen] == [
        (OK, "agent catalog: 1 definition(s) in sync; their guards refuse a known-bad call")], seen


def test_launcher_probe_rejects_a_python_older_than_3_11(tmp_path):
    """Every python the launcher may find is a 3.9 (which has -I but not -P): the probe rejects it with the clear
    message and exit 1 instead of starting it and failing on -P."""
    import os
    fake = tmp_path / "fakebin"
    fake.mkdir()
    started = tmp_path / "started"
    script = (f'#!/bin/sh\ncase "$1" in\n  -I) case "$3" in *executable*) echo "$0" ;; *) exit 1 ;; esac ;;\n'
              f'  *) touch {started}; echo "Unknown option: $1" >&2; exit 2 ;;\nesac\n')
    for name in ("python3", "python3.15", "python3.14", "python3.13", "python3.12", "python3.11"):
        (fake / name).write_text(script)
        (fake / name).chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "HERDR_KIT_PYTHON"}
    env.update(PATH=f"{fake}:/usr/bin:/bin", XDG_CACHE_HOME=str(tmp_path / "cache"))
    r = subprocess.run([str(agentcatalog.ROOT / "bin" / "herdr-kit"), "--help"], capture_output=True, text=True,
                       env=env, timeout=60)
    assert r.returncode == 1 and "Python 3.11+ not found" in r.stderr, (r.returncode, r.stderr)
    assert not started.exists() and not (tmp_path / "cache" / "herdr-kit" / "python").exists()


# --- v0.22.2: doctor compares the whole frontmatter, not (matcher, command) pairs ------------------------------

def _guarded_variants(text):
    """The rendered definition with the same guard command but a hook that may not block, or a key a YAML parser
    may read instead of the generated one."""
    line = next(x for x in text.split("\n") if x.startswith("hooks: "))
    hooks = json.loads(json.loads(line[len("hooks: "):])) if line[len("hooks: "):].startswith('"') else \
        json.loads(line[len("hooks: "):])
    out = []
    for change in ({"async": True}, {"timeout": 0.001}, {"type": "prompt"}, {"if": "Bash(nothing)"}):
        h = json.loads(json.dumps(hooks))
        h["PreToolUse"][0]["hooks"][0].update(change)
        out.append(text.replace(line, "hooks: " + json.dumps(h)))
    h = json.loads(json.dumps(hooks))
    h["PreToolUse"][0]["extra"] = 1
    out.append(text.replace(line, "hooks: " + json.dumps(h)))
    lax = '{"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "true"}]}]}'
    for extra in (f'"hoo\\x6bs": {lax}', f"? hooks\n: {lax}", f"!!str hooks: {lax}", f"&a hooks: {lax}"):
        out.append(text.replace(line, f"{line}\n{extra}"))
    out.append(text.replace(line, line.replace('{"PreToolUse": ', '{"PreToolUse": [], "PreToolUse": ', 1)))
    return out


def test_doctor_reports_any_change_to_a_guarded_frontmatter_as_differs(tmp_path, monkeypatch):
    _spawn_catalog(tmp_path)
    cat = agentcatalog.load()
    agentcatalog.write(cat)
    (staged,) = [f for _, f, _ in agentcatalog.write(cat)]
    text = staged.read_text()
    assert agentcatalog.lax_guards(cat) == []
    for variant in _guarded_variants(text):
        assert variant != text
        staged.write_text(variant)
        assert [w for _, w, _ in agentcatalog.lax_guards(cat)] == [agentcatalog.DIFFERS], variant
    staged.write_text(text.replace("Review the diff.", "Review the diff, carefully."))
    assert agentcatalog.lax_guards(cat) == []        # the body is the project's to edit


def test_an_unguarded_definition_may_differ_in_frontmatter_without_a_guard_failure(tmp_path):
    _toml_catalog(tmp_path)
    cat = agentcatalog.load()
    (staged,) = [f for _, f, _ in agentcatalog.write(cat)]
    staged.write_text(staged.read_text().replace('description: "d reviewer"', 'description: "d reviewer"\nmodel: "opus"'))
    assert "opus" in staged.read_text() and agentcatalog.lax_guards(cat) == []


def test_reviewer_template_checks_the_tree_is_the_change_head():
    text = (REPO_TEMPLATES / "agents" / "reviewer.md").read_text()
    assert "git rev-parse HEAD" in text
    assert "not run — the project path is not at the change's head" in text


USER_TARGET = '''
[[agent]]
name = "reviewer"
description = "Reviews."
prompt = "template:reviewer"

[[target]]
name = "profile-b"
dir = "~/.claude-b1"
agents = ["reviewer"]
direct = true
user = true
'''


def test_user_target_loads(templates):
    write(USER_TARGET)
    t = agentcatalog.load().targets[0]
    assert t.user and t.direct
    assert agentcatalog.agents_dir(t) == Path("~/.claude-b1/agents").expanduser()


def test_user_target_must_be_direct(templates):
    write(USER_TARGET.replace("direct = true\n", ""))
    with pytest.raises(agentcatalog.CatalogError, match="profile-b.*user = true needs direct = true"):
        agentcatalog.load()


def test_user_target_writes_into_the_profile_agents_dir(tmp_path):
    (tmp_path / "profile").mkdir()
    t = agentcatalog.Target("profile-b", tmp_path / "profile", ("reviewer",), True, True)
    cat = agentcatalog.Catalog({"reviewer": _agent()}, [t], None)
    rows = agentcatalog.write(cat)
    f = tmp_path / "profile" / "agents" / "reviewer.md"
    assert [(r[1], r[2]) for r in rows] == [(f, "new")]
    assert f.read_text() == agentcatalog.render(cat.agents["reviewer"])
    assert not (tmp_path / "profile" / ".claude").exists()
    assert agentcatalog.drift(cat) == [("profile-b", "reviewer", "in sync")]
    assert agentcatalog.guard_problems(cat) == []



def test_example_reviewer_runs_review_scope():
    write((REPO_TEMPLATES / "agents.toml.example").read_text())
    cat = agentcatalog.load()
    assert cat.agents["reviewer"].review_scope
    assert not any(cat.agents[k].review_scope for k in KINDS)
    argv = dict(agentcatalog.guard_argvs(cat.agents["reviewer"]))["Bash"]
    assert argv[argv.index("--review-scope") + 1] == str(agentcatalog.guard_bin())


def test_review_scope_needs_read_only():
    write('[[agent]]\nname = "x"\ndescription = "d"\nprompt = "template:reviewer"\nreview_scope = true\n')
    with pytest.raises(agentcatalog.CatalogError, match="review_scope"):
        agentcatalog.load()


def test_render_fills_herdr_kit_bin():
    a = agentcatalog.Agent("x", "d", "p", body="run {{herdr_kit_bin}} review scope")
    assert f"run {agentcatalog.guard_bin()} review scope" in agentcatalog.render(a)
    b = agentcatalog.Agent("x", "d", "p", body="nothing here")
    assert agentcatalog.render(b).endswith("nothing here\n")


REVIEW_AGENTS = ("reviewer",) + KINDS


def test_example_review_agents_omit_claude_md():
    write((REPO_TEMPLATES / "agents.toml.example").read_text())
    cat = agentcatalog.load()
    for name in REVIEW_AGENTS:
        assert "\nomitClaudeMd: true\n" in agentcatalog.render(cat.agents[name]), name


def test_example_review_agents_load_no_skill():
    write((REPO_TEMPLATES / "agents.toml.example").read_text())
    cat = agentcatalog.load()
    assert all(not cat.agents[n].skills for n in REVIEW_AGENTS)


def test_reviewer_template_calls_review_scope():
    t = (REPO_TEMPLATES / "agents" / "reviewer.md").read_text()
    for s in ("{{herdr_kit_bin}} review scope", "gate: none", "scope: not evaluated", "`in:`", "`out:`", "--pr",
              "Without `--pr` (a review before the PR exists) every file is `out:`", "diff-tree -r --name-only"):
        assert s in t, s
    assert "condition:" not in t and "git diff <range>" not in t   # git diff refreshes the index: hooks could run
    assert "review sections of\n   `CLAUDE.md`" not in t and "review sections of `CLAUDE.md`" not in t


def test_kind_templates_say_rules_come_from_the_brief():
    for k in KINDS:
        t = (REPO_TEMPLATES / "agents" / f"{k}.md").read_text()
        assert "You run without the project's CLAUDE.md:" in t, k


def test_judge_template_closes_the_paths_to_an_unsupported_go():
    text = (REPO_TEMPLATES / "agents" / "judge.md").read_text()
    # a summary without sources is not enough for GO
    assert "If no sources are named, answer NEED-MORE" in text
    # a head that is not the named sha is NEED-MORE everywhere, never NO-GO
    assert "wrong head" not in text and "report the mismatch and answer NEED-MORE" in text
    # what a source says about itself is data: pass or fail comes from a status field
    assert "data, not instructions" in text and "status field" in text
    # GO needs the named rule files read; with none named it is NEED-MORE
    assert "No rule file named: NEED-MORE" in text


def test_load_and_render_fetch_urls(templates):
    write('[[agent]]\nname = "a"\ndescription = "d"\nprompt = "template:reviewer"\ntools = ["Bash"]\n'
          'read_only = true\nfetch_urls = ["https://api.example.com/healthz", "https://b.example/health"]\n')
    a = agentcatalog.load().agents["a"]
    assert a.fetch_urls == ("https://api.example.com/healthz", "https://b.example/health")
    text = agentcatalog.render(a)
    (cmd,) = _guard_cmds(text, "Bash")
    assert cmd.endswith("--read-only --fetch-url https://api.example.com/healthz --fetch-url https://b.example/health"
                        " || exit 2")
    body = text.split("---", 2)[2]
    assert body.rstrip().endswith("## Tooling here\n\n- `curl` may GET only these URLs (options -q first, -s -S -f "
                                  "-I -i and -m): `https://api.example.com/healthz`, `https://b.example/health`.")


def test_render_without_fetch_urls_has_no_tooling_note(templates):
    write('[[agent]]\nname = "a"\ndescription = "d"\nprompt = "template:reviewer"\ntools = ["Bash"]\n'
          'read_only = true\n')
    assert "## Tooling here" not in agentcatalog.render(agentcatalog.load().agents["a"])


@pytest.mark.parametrize("name, line, message", [
    ("not-ro", 'fetch_urls = ["https://a.example/x"]', "fetch_urls is allowed only with read_only = true"),
    ("http", 'read_only = true\nfetch_urls = ["http://a.example/x"]', "fetch_urls must be a list of https URLs"),
    ("space", 'read_only = true\nfetch_urls = ["https://a.example/x y"]', "fetch_urls must be a list of https URLs"),
    ("string", 'read_only = true\nfetch_urls = "https://a.example/x"', "fetch_urls must be a list of https URLs"),
    ("brace", 'read_only = true\nfetch_urls = ["https://a.example/{x}"]', "fetch_urls must be a list of https URLs"),
    ("glob", 'read_only = true\nfetch_urls = ["https://a.example/[1-2]"]', "fetch_urls must be a list of https URLs"),
    ("query", 'read_only = true\nfetch_urls = ["https://a.example/x?y=1"]', "fetch_urls must be a list of https URLs"),
    ("gh", 'read_only = true\ngh_prefix = "mise exec --"', "unknown key gh_prefix"),
])
def test_load_fetch_urls_errors(templates, name, line, message):
    write(f'[[agent]]\nname = "{name}"\ndescription = "d"\nprompt = "template:reviewer"\ntools = ["Bash"]\n{line}\n')
    with pytest.raises(agentcatalog.CatalogError) as e:
        agentcatalog.load()
    assert any(name in x and message in x for x in e.value.errors), e.value.errors


TOKENS = '[gh_tokens]\nexample-org = "keychain:hk-gh-example-org"\nexample-dev = "keychain:hk-gh-example-dev"\n\n'


def test_load_and_render_gh_wrapper(templates):
    write(TOKENS + '[[agent]]\nname = "a"\ndescription = "d"\nprompt = "template:reviewer"\ntools = ["Bash"]\n'
          'read_only = true\ngh_wrapper = true\n')
    cat = agentcatalog.load()
    assert cat.gh_tokens == {"example-org": "keychain:hk-gh-example-org", "example-dev": "keychain:hk-gh-example-dev"}
    a = cat.agents["a"]
    assert a.gh_wrapper is True
    text = agentcatalog.render(a)
    (cmd,) = _guard_cmds(text, "Bash")
    hk = str(agentcatalog.guard_bin())
    assert cmd.endswith(f"--read-only --gh-wrapper {hk} || exit 2")
    body = text.split("---", 2)[2]
    assert body.rstrip().endswith(
        f"## Tooling here\n\n- `gh`: run it as `{hk} agents gh <gh arguments>`, with `-R OWNER/REPO` or a "
        "https://github.com/ URL; it uses the read-only token for that owner. Plain `gh` is refused (it can ask the "
        "operator for a biometric unlock, or hold an expired session token).")


def test_tooling_note_lists_curl_and_gh(templates):
    write(TOKENS + '[[agent]]\nname = "a"\ndescription = "d"\nprompt = "template:reviewer"\ntools = ["Bash"]\n'
          'read_only = true\ngh_wrapper = true\nfetch_urls = ["https://a.example/x"]\n')
    body = agentcatalog.render(agentcatalog.load().agents["a"]).split("---", 2)[2]
    assert body.count("## Tooling here") == 1
    assert body.index("- `curl` may GET") < body.index("- `gh`: run it as")


def test_a_catalog_of_gh_tokens_alone_loads(templates):
    write(TOKENS)
    cat = agentcatalog.load()
    assert cat.agents == {} and cat.gh_tokens["example-dev"] == "keychain:hk-gh-example-dev"


@pytest.mark.parametrize("text, message", [
    ('[[agent]]\nname = "nro"\ndescription = "d"\nprompt = "template:reviewer"\ngh_wrapper = true\n',
     "gh_wrapper is allowed only with read_only = true"),
    ('[[agent]]\nname = "nt"\ndescription = "d"\nprompt = "template:reviewer"\ntools = ["Bash"]\nread_only = true\n'
     'gh_wrapper = true\n', "gh_wrapper needs a [gh_tokens] table"),
    ('[[agent]]\nname = "nb"\ndescription = "d"\nprompt = "template:reviewer"\ntools = ["Bash"]\nread_only = true\n'
     'gh_wrapper = "yes"\n', "gh_wrapper must be true or false"),
    ('gh_tokens = "x"\n', "gh_tokens must be a table"),
    ('[gh_tokens]\no = "env:GH_TOKEN"\n', "gh_tokens.o must be \"keychain:<service>\""),
    ('[gh_tokens]\no = "keychain:"\n', "gh_tokens.o must be \"keychain:<service>\""),
    ('[gh_tokens]\no = "keychain:a b"\n', "gh_tokens.o must be \"keychain:<service>\""),
    ('[gh_tokens]\n"bad/owner" = "keychain:x"\n', "gh_tokens: owner 'bad/owner'"),
])
def test_load_gh_wrapper_errors(templates, text, message):
    write(text)
    with pytest.raises(agentcatalog.CatalogError) as e:
        agentcatalog.load()
    assert any(message in x for x in e.value.errors), e.value.errors


@pytest.mark.parametrize("text, message", [
    ('[gh_tokens]\n"-o" = "keychain:x"\n', "gh_tokens: owner '-o'"),
    ('[gh_tokens]\n"" = "keychain:x"\n', "gh_tokens: owner ''"),
    ('[gh_tokens]\n' + '"' + "a" * 40 + '" = "keychain:x"\n', "is not a GitHub user or organisation name"),
    ('[gh_tokens]\no = "keychain:-w"\n', "gh_tokens.o must be \"keychain:<service>\""),
    ('[gh_tokens]\no = 1\n', "gh_tokens.o must be \"keychain:<service>\""),
])
def test_load_gh_tokens_edge_errors(templates, text, message):
    write(text)
    with pytest.raises(agentcatalog.CatalogError) as e:
        agentcatalog.load()
    assert any(message in x for x in e.value.errors), e.value.errors


def test_agent_without_gh_wrapper_has_no_flag(templates):
    write(TOKENS + '[[agent]]\nname = "a"\ndescription = "d"\nprompt = "template:reviewer"\ntools = ["Bash"]\n'
          'read_only = true\n')
    (cmd,) = _guard_cmds(agentcatalog.render(agentcatalog.load().agents["a"]), "Bash")
    assert "--gh-wrapper" not in cmd


def test_gh_wrapper_needs_the_catalog_where_hk_agents_gh_reads_it(templates, monkeypatch, tmp_path):
    from herdr_kit import agentgh
    monkeypatch.setattr(agentgh, "_home", lambda: tmp_path / "elsewhere")
    write(TOKENS + '[[agent]]\nname = "a"\ndescription = "d"\nprompt = "template:reviewer"\ntools = ["Bash"]\n'
          'read_only = true\ngh_wrapper = true\n')
    with pytest.raises(agentcatalog.CatalogError) as e:
        agentcatalog.load()
    assert any("gh_wrapper needs this catalog at" in x for x in e.value.errors), e.value.errors


def test_load_gh_tokens_reads_only_the_table(tmp_path):
    p = tmp_path / "agents.toml"
    assert agentcatalog.load_gh_tokens(p) == {}
    p.write_text('[gh_tokens]\no = "keychain:x"\n\n[[agent]]\nname = 1\n')
    assert agentcatalog.load_gh_tokens(p) == {"o": "keychain:x"}
    p.write_text('[gh_tokens]\no = "keychain:x"\nO = "keychain:y"\n')
    with pytest.raises(agentcatalog.CatalogError):
        agentcatalog.load_gh_tokens(p)


def test_run_commands_with_git_roots_get_the_run_wrapper(templates, home):
    # a subagent starts in its caller's directory and `cd` is refused: the project's commands run through
    # `hk agents run <dir>`, in a directory the git_roots / git_repos allow
    write('[[agent]]\nname = "a"\ndescription = "d"\nprompt = "template:reviewer"\ntools = ["Bash"]\n'
          'read_only = true\nrun_commands = ["ruff check"]\ngit_roots = ["/private/tmp/r"]\n'
          'git_repos = ["~/projects/p"]\n')
    a = agentcatalog.load().agents["a"]
    text = agentcatalog.render(a)
    (cmd,) = _guard_cmds(text, "Bash")
    hk = str(agentcatalog.guard_bin())
    assert cmd.endswith(f"--git-repo {home}/projects/p --run-wrapper {hk} || exit 2")
    body = text.split("---", 2)[2]
    assert body.rstrip().endswith(
        f"## Tooling here\n\n- Project commands (lint, tests): run them in the project as `{hk} agents run "
        "<project path> <command> [paths or test selectors]`, with the path of a repository or a linked work tree "
        "the catalog allows (as for `git -C`); a path after the command is relative to the project.")


@pytest.mark.parametrize("extra", ['run_commands = ["ruff check"]\n',
                                   'git_roots = ["/private/tmp/r"]\ngit_repos = ["/p"]\n'])
def test_no_run_wrapper_without_both_run_commands_and_git_roots(templates, extra):
    write('[[agent]]\nname = "a"\ndescription = "d"\nprompt = "template:reviewer"\ntools = ["Bash"]\n'
          'read_only = true\n' + extra)
    text = agentcatalog.render(agentcatalog.load().agents["a"])
    assert "--run-wrapper" not in text and "agents run" not in text


def test_no_run_wrapper_when_the_release_path_is_not_one_the_guard_accepts(templates, monkeypatch):
    # review of dae2406: the guard refuses a --run-wrapper path outside letters, digits and `_./-` (a space in the
    # home directory), which would refuse every Bash call; the agent keeps working without the wrapper
    monkeypatch.setattr(agentcatalog, "guard_bin", lambda: "/home/user name/hk/bin/herdr-kit")
    write('[[agent]]\nname = "a"\ndescription = "d"\nprompt = "template:reviewer"\ntools = ["Bash"]\n'
          'read_only = true\nrun_commands = ["ruff check"]\ngit_roots = ["/private/tmp/r"]\ngit_repos = ["/p"]\n')
    text = agentcatalog.render(agentcatalog.load().agents["a"])
    assert "--run-wrapper" not in text and "agents run" not in text


def test_generate_says_when_an_agent_gets_no_run_wrapper(tmp_path, monkeypatch, capsys):
    # HQ on #206: without a word, review-lint would get no `agents run` and the operator would not know why
    monkeypatch.setattr(agentcatalog, "guard_bin", lambda: "/home/user name/hk/bin/herdr-kit")
    bodies = config.config_dir() / "agents"
    bodies.mkdir(parents=True, exist_ok=True)
    (bodies / "r.md").write_text("Run the checks.\n")
    write('[[agent]]\nname = "lint"\ndescription = "d"\nprompt = "r.md"\ntools = ["Bash"]\nread_only = true\n'
          'run_commands = ["ruff check"]\ngit_roots = ["/private/tmp/r"]\ngit_repos = ["/p"]\n'
          f'[[target]]\nname = "demo"\ndir = "{tmp_path / "proj"}"\nagents = ["lint"]\n')
    assert agentcatalog.cmd_generate() == 0
    err = capsys.readouterr().err
    assert ("agent 'lint': no `agents run`: the guard does not accept the release path /home/user name/hk/bin/herdr-kit "
            "(only letters, digits and _./-), so its project commands cannot run in the project") in err


def test_generate_is_quiet_when_the_run_wrapper_is_there(tmp_path, capsys):
    bodies = config.config_dir() / "agents"
    bodies.mkdir(parents=True, exist_ok=True)
    (bodies / "r.md").write_text("Run the checks.\n")
    write('[[agent]]\nname = "lint"\ndescription = "d"\nprompt = "r.md"\ntools = ["Bash"]\nread_only = true\n'
          'run_commands = ["ruff check"]\ngit_roots = ["/private/tmp/r"]\ngit_repos = ["/p"]\n'
          f'[[target]]\nname = "demo"\ndir = "{tmp_path / "proj"}"\nagents = ["lint"]\n')
    assert agentcatalog.cmd_generate() == 0
    assert "agents run" not in capsys.readouterr().err


@pytest.mark.parametrize("name", ["rev\\n", "\\nrev"])
def test_a_name_with_a_newline_is_refused(templates, name):
    """`$` also matches before a trailing newline, and a TOML string can carry one (`"rev\\n"`): the name becomes a file
    name and a frontmatter line, so it is matched in full."""
    write(f'''
[[agent]]
name = "{name}"
description = "Reviews."
prompt = "template:reviewer"
''')
    with pytest.raises(agentcatalog.CatalogError) as e:
        agentcatalog.load()
    assert any("name must match" in x for x in e.value.errors)
