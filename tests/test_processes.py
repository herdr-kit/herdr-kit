# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import io
import json

import pytest

from herdr_kit import cli, config, processes


@pytest.fixture
def cfg(home, write_config):
    write_config('[features]\nhq = true\n[hq]\npath = "~/hq"\n')
    return config.load(check_paths=False)


def _meta(path):
    lines = path.read_text().splitlines()
    end = lines.index("---", 1)
    return dict(line.split(": ", 1) if ": " in line else (line.rstrip(":"), "") for line in lines[1:end])


def test_add_writes_one_markdown_file_with_frontmatter(cfg, home):
    f = processes.add(cfg, "legal-question", when="a legal or compliance question",
                      route="ask the legal specialist (hk map --section specialists)", body="Brief: ...\n",
                      model="sonnet", now=1793100000)
    assert f == home / "hq" / "processes" / "legal-question.md"
    meta = _meta(f)
    assert meta["name"] == "legal-question" and meta["when"] == "a legal or compliance question"
    assert meta["route"].startswith("ask the legal specialist") and meta["model"] == "sonnet"
    assert meta["created"].startswith("2026-") and meta["used"] == "0" and meta["last_used"] == ""
    assert f.read_text().rstrip().endswith("Brief: ...")


def test_add_refuses_an_existing_name_unless_replace(cfg, home):
    processes.add(cfg, "p", when="w", route="r", body="one\n")
    with pytest.raises(SystemExit, match="--replace"):
        processes.add(cfg, "p", when="w", route="r", body="two\n")
    processes.add(cfg, "p", when="w2", route="r", body="two\n", replace=True)
    assert "two" in (home / "hq" / "processes" / "p.md").read_text()
    assert any("one" in b.read_text() for b in config.backup_dir().glob("p.md.bak-*"))


@pytest.mark.parametrize("name", ["", "../x", "a/b", "A B", "-x"])
def test_process_name_cannot_escape_the_folder(cfg, home, name):
    with pytest.raises(SystemExit, match="name: lowercase letters, digits and -"):
        processes.add(cfg, name, when="w", route="r", body="b")
    assert not (home / "hq" / "x.md").exists() and not (home / "x.md").exists()
    assert not (home / "hq" / "processes").exists()


def test_find_ranks_by_words_in_name_when_and_body(cfg):
    processes.add(cfg, "legal-question", when="a contract clause", route="grc", body="ask about terms")
    processes.add(cfg, "release-cut", when="cutting a release", route="release-engineer", body="legal notice check")
    found = processes.find(cfg, ["Legal"])
    assert [f["name"] for f in found] == ["legal-question", "release-cut"]
    assert found[0]["score"] == 3 and found[1]["score"] == 1
    assert set(found[0]) == {"name", "when", "route", "model", "score", "used", "last_used"}
    assert processes.find(cfg, ["clause", "contract"])[0]["score"] == 4


def test_find_returns_at_most_five(cfg):
    for i in range(7):
        processes.add(cfg, f"p{i}", when="deploy", route="r", body="b")
    assert len(processes.find(cfg, ["deploy"])) == 5


def test_find_without_folder_or_match(cfg, home):
    assert processes.find(cfg, ["anything"]) == []
    assert not (home / "hq" / "processes").exists()
    processes.add(cfg, "p", when="w", route="r", body="b")
    assert processes.find(cfg, ["zzz"]) == []


def test_show_bumps_used_and_last_used(cfg, home):
    f = processes.add(cfg, "p", when="w", route="r", body="the brief\n")
    text = processes.show(cfg, "p", now=1793100000)
    assert "the brief" in text
    meta = _meta(f)
    assert meta["used"] == "1" and meta["last_used"].startswith("2026-")
    processes.show(cfg, "p")
    assert _meta(f)["used"] == "2"
    with pytest.raises(SystemExit, match="no process named"):
        processes.show(cfg, "nope")


def test_multiline_values_stay_on_one_line(cfg):
    f = processes.add(cfg, "p", when="two\nlines", route="r", body="b")
    assert _meta(f)["when"] == "two lines"


def test_listing(cfg):
    assert processes.listing(cfg) == []
    processes.add(cfg, "b", when="w", route="r", body="x")
    processes.add(cfg, "a", when="w", route="r", body="x")
    assert [p["name"] for p in processes.listing(cfg)] == ["a", "b"]


def test_cli_process_add_reads_the_body_from_file_or_stdin(cfg, home, capsys, monkeypatch):
    body = home / "b.md"
    body.write_text("from file\n")
    assert cli.main(["process", "add", "n1", "--when", "w", "--route", "r", "--file", str(body)]) == 0
    monkeypatch.setattr("sys.stdin", io.StringIO("from stdin\n"))
    assert cli.main(["process", "add", "n2", "--when", "w", "--route", "r"]) == 0
    assert "from file" in (home / "hq" / "processes" / "n1.md").read_text()
    assert "from stdin" in (home / "hq" / "processes" / "n2.md").read_text()
    capsys.readouterr()
    assert cli.main(["process", "find", "zzz"]) == 0
    assert "no process matches" in capsys.readouterr().out
    assert cli.main(["process", "list", "--json"]) == 0
    assert [p["name"] for p in json.loads(capsys.readouterr().out)] == ["n1", "n2"]
    assert cli.main(["process", "show", "n1"]) == 0
    assert "from file" in capsys.readouterr().out


def test_show_keeps_a_hand_written_file_without_name_and_its_extra_keys(cfg, home):
    d = processes.folder(cfg)
    d.mkdir(parents=True)
    (d / "legal.md").write_text("---\nwhen: contracts\nroute: grc\nowner: hq\n---\n\nAsk GRC.\n")
    assert [r["name"] for r in processes.find(cfg, ["contracts"])] == ["legal"]
    processes.show(cfg, "legal")
    meta = _meta(d / "legal.md")
    assert meta["name"] == "legal" and meta["owner"] == "hq" and meta["used"] == "1"
    assert [r["name"] for r in processes.find(cfg, ["contracts"])] == ["legal"]
    processes.show(cfg, "legal")                       # still opens by the name find returned
    assert _meta(d / "legal.md")["used"] == "2"


def test_find_and_list_skip_entries_that_cannot_be_read(cfg, home):
    processes.add(cfg, "deploy", "deploys", "ops", "Run it.")
    d = processes.folder(cfg)
    (d / "dir.md").mkdir()
    (d / "gone.md").symlink_to(d / "nowhere")
    assert [r["name"] for r in processes.find(cfg, ["deploys"])] == ["deploy"]
    assert [r["name"] for r in processes.listing(cfg)] == ["deploy"]


def test_show_keeps_frontmatter_lines_without_a_colon_as_they_were(cfg):
    d = processes.folder(cfg)
    d.mkdir(parents=True)
    (d / "deploy.md").write_text("---\nname: deploy\nwhen: deploys\ntags:\n  - prod\n  - ops\n---\n\nRun it.\n")
    processes.show(cfg, "deploy")
    text = (d / "deploy.md").read_text()
    assert "\n  - prod\n  - ops\n" in text and "- prod:" not in text



def test_show_keeps_a_block_and_a_comment_under_our_own_keys(cfg):
    d = processes.folder(cfg)
    d.mkdir(parents=True)
    (d / "deploy.md").write_text("---\nname: deploy\nwhen: deploys\n# reviewed by ops\nroute:\n  - api\n  - ops\n"
                                 "---\n\nRun it.\n")
    processes.show(cfg, "deploy")
    text = (d / "deploy.md").read_text()
    assert "when: deploys\n# reviewed by ops\n" in text and "route:\n  - api\n  - ops\n" in text
    assert "used: 1\n" in text


def test_show_keeps_a_line_above_the_first_key_on_top(cfg):
    d = processes.folder(cfg)
    d.mkdir(parents=True)
    (d / "deploy.md").write_text("---\n# written by ops\nname: deploy\nwhen: deploys\n---\n\nRun it.\n")
    processes.show(cfg, "deploy")
    assert (d / "deploy.md").read_text().startswith("---\n# written by ops\nname: deploy\n")

class _Tty(io.StringIO):
    def isatty(self):
        return True


@pytest.mark.parametrize("stdin", [_Tty(""), io.StringIO(""), io.StringIO(" \n")])
def test_cli_process_add_refuses_a_terminal_or_an_empty_brief(cfg, home, monkeypatch, stdin):
    monkeypatch.setattr("sys.stdin", stdin)
    with pytest.raises(SystemExit, match="brief"):
        cli.main(["process", "add", "n1", "--when", "w", "--route", "r"])
    assert not (home / "hq" / "processes" / "n1.md").exists()
