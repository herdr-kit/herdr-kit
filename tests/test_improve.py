# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import json

import pytest

from herdr_kit import cli, config, improve

DAY = 86400
T0 = 1_793_000_000.0        # 2026-10-26 (UTC)


@pytest.fixture
def cfg(home, write_config):
    write_config('[features]\nhq = true\n[hq]\npath = "~/hq"\n')
    return config.load(check_paths=False)


def test_improve_add_list_close_round_trip(cfg, capsys, monkeypatch):
    a = improve.add(cfg, "cheaper review lint", "23 runs on Haiku held", now=T0)
    b = improve.add(cfg, "fewer status wakes", "40% of turns", signal="woken turns down", now=T0 + 60)
    improve.close(cfg, a, "review-lint stays on Haiku", now=T0 + 120)
    items = {i["id"]: i for i in improve.items(cfg)}
    assert items[a]["status"] == "done" and items[a]["result"] == "review-lint stays on Haiku"
    assert items[b]["status"] == "open" and items[b]["signal"] == "woken turns down"
    monkeypatch.setattr(improve.time, "time", lambda: T0 + 300)
    assert cli.main(["improve", "list", "--json"]) == 0
    assert {i["id"] for i in json.loads(capsys.readouterr().out)} == {a, b}
    assert cli.main(["improve", "list"]) == 0
    out = capsys.readouterr().out
    assert out.index(b) < out.index(a)              # open first
    assert out.rstrip().endswith("this week: 1 done, 0 dropped, 1 open")


def test_improve_ids_are_per_day_and_unique(cfg):
    ids = [improve.add(cfg, f"t{i}", "why", now=T0 + i) for i in range(3)]
    assert [i.rsplit("-", 1)[1] for i in ids] == ["1", "2", "3"] and len(set(ids)) == 3
    assert improve.add(cfg, "next day", "why", now=T0 + DAY).endswith("-1")


def test_improve_ledger_edge_cases(cfg):
    a = improve.add(cfg, "x", "why", now=T0)
    with open(improve.path(cfg), "a") as f:
        f.write("{broken\n")
    assert [i["id"] for i in improve.items(cfg)] == [a]
    with pytest.raises(SystemExit, match="20991231-9"):
        improve.close(cfg, "20991231-9", "r")
    improve.close(cfg, a, "r", dropped=True, now=T0 + 1)
    assert improve.items(cfg)[0]["status"] == "dropped"
    with pytest.raises(SystemExit, match="closed"):
        improve.close(cfg, a, "again")
    with pytest.raises(SystemExit, match="--why"):
        cli.main(["improve", "add", "no", "reason"])


def test_improve_writes_only_its_file(cfg):
    a = improve.add(cfg, "x", "why", now=T0)
    improve.close(cfg, a, "r", now=T0 + 1)
    assert [p.name for p in cfg.hq_dir.iterdir()] == ["improvements.jsonl"]


def test_improve_survives_a_line_that_is_not_utf8_and_a_ledger_without_a_final_newline(cfg):
    a = improve.add(cfg, "x", "why", now=T0)
    with open(improve.path(cfg), "ab") as f:
        f.write(b"\xff\xfe not utf-8\n" + json.dumps({"event": "add", "id": "20261026-9", "title": "y",
                                                       "why": "w"}).encode())
    b = improve.add(cfg, "z", "why", now=T0 + 1)
    assert [i["id"] for i in improve.items(cfg)] == [a, "20261026-9", b]


@pytest.mark.parametrize("args, says", [
    (["improve", "close", "20991231-9", "--result", "r"], "20991231-9"),
    (["improve", "close", "--result", "r"], "one id"),
    (["improve", "list", "--days", "0"], "--days"),
    (["improve", "add", "--why", "w"], "title"),
])
def test_improve_cli_refusals_exit_non_zero(cfg, args, says):
    with pytest.raises(SystemExit, match=says) as e:
        cli.main(args)
    assert e.value.code not in (0, None)


def test_improve_cli_close_and_list_open(cfg, capsys):
    a = improve.add(cfg, "x", "why", now=T0)
    b = improve.add(cfg, "y", "why", now=T0 + 1)
    assert cli.main(["improve", "close", a, "--result", "kept", "--dropped"]) == 0
    capsys.readouterr()
    assert cli.main(["improve", "list", "--open", "--json"]) == 0
    assert [i["id"] for i in json.loads(capsys.readouterr().out)] == [b]


def _add_many(cfg, n):
    for i in range(n):
        improve.add(cfg, f"t{i}", "why", now=T0)


def test_improve_parallel_adds_get_distinct_ids(cfg):
    import multiprocessing
    ctx = multiprocessing.get_context("fork")
    procs = [ctx.Process(target=_add_many, args=(cfg, 15)) for _ in range(3)]
    for p in procs:
        p.start()
    for p in procs:
        p.join()
    ids = [i["id"] for i in improve.items(cfg)]
    assert len(ids) == 45 and len(set(ids)) == 45
