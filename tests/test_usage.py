# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Weekly usage per Claude profile: `bin/hk-statusline` writes a snapshot from Claude Code's status line input and
runs the status line command it wraps; `hk usage` shows every profile of the config.

A status line script owned by a plugin is overwritten by that plugin's update hook, so the snapshot lives in a
wrapper herdr-kit ships, not in a patched copy of someone else's script (2026-10-14: the snapshot stopped at 19:15)."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from herdr_kit import cli, handoff, usage

ROOT = Path(__file__).resolve().parents[1]
NOW = 1_800_000_000

INPUT = {"session_id": "x", "model": {"display_name": "Opus"},
         "rate_limits": {"five_hour": {"used_percentage": 23.6, "resets_at": NOW + 3600},
                         "seven_day": {"used_percentage": 97.2, "resets_at": str(NOW + 86400)}}}


def snap(home, profile):
    return json.loads((home / ".local" / "state" / "herdr-kit" / "usage" / f"{profile}.json").read_text())


def test_record_writes_the_snapshot_of_the_profile(home):
    assert usage.record(INPUT, str(home / ".claude_c"), now=NOW) == home / ".local/state/herdr-kit/usage/claude_c.json"
    assert snap(home, "claude_c") == {"profile": "claude_c", "at": NOW, "seven_day_pct": 97,
                                      "seven_day_resets_at": str(NOW + 86400), "five_hour_pct": 23,
                                      "five_hour_resets_at": str(NOW + 3600)}


def test_the_default_profile_and_the_env_dir(home, monkeypatch):
    usage.record(INPUT, None, now=NOW)
    assert snap(home, "claude")["profile"] == "claude"
    monkeypatch.setenv("HERDR_KIT_USAGE_DIR", str(home / "elsewhere"))
    usage.record(INPUT, str(home / ".claude_b"), now=NOW)
    assert (home / "elsewhere" / "claude_b.json").exists()


@pytest.mark.parametrize("data", [{}, {"rate_limits": {}}, {"rate_limits": {"seven_day": {}}}, "not a dict"])
def test_no_weekly_figure_writes_nothing(home, data):
    assert usage.record(data, str(home / ".claude_c"), now=NOW) is None
    assert not (home / ".local/state/herdr-kit/usage").exists()


def test_handoff_reads_what_record_writes(home, write_config):
    write_config(f'[[session]]\nname = "s"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_c" }}\nprojects = []\n')
    usage.record(INPUT, str(home / ".claude_c"), now=NOW)
    from herdr_kit import config
    assert handoff.usage_snapshot(config.load().session("s"))["seven_day_pct"] == 97


def run_wrapper(home, stdin, *inner, env=None):
    e = {**os.environ, "HOME": str(home), "CLAUDE_CONFIG_DIR": str(home / ".claude_c"), **(env or {})}
    return subprocess.run([str(ROOT / "bin" / "hk-statusline"), *inner], input=stdin, capture_output=True,
                          text=True, env=e, timeout=30)


def test_the_wrapper_records_and_passes_the_input_to_the_wrapped_command(home):
    inner = home / "inner.sh"
    inner.write_text("#!/bin/sh\nn=$(cat | wc -c | tr -d ' '); echo \"line:$n arg=$1\"\nexit 3\n")
    inner.chmod(0o755)
    text = json.dumps(INPUT)
    r = run_wrapper(home, text, str(inner), "one")
    assert r.stdout == f"line:{len(text.encode())} arg=one\n" and r.returncode == 3
    assert snap(home, "claude_c")["seven_day_pct"] == 97


def test_the_wrapper_never_breaks_the_status_line(home):
    """Bad input, an unwritable state dir: the wrapped command still runs and its line is shown."""
    (home / ".local").mkdir()
    (home / ".local" / "state").write_text("a file where a dir should be")
    r = run_wrapper(home, "{not json", "/bin/echo", "ok")
    assert r.stdout == "ok\n" and r.returncode == 0 and r.stderr == ""


def test_the_wrapper_runs_the_command_without_mise_shims_on_path(home):
    """A status line runs on every refresh in every pane's directory: a tool reached through a mise shim loads that
    project's mise env each time (2026-10-21: `jq` via a shim started an `op` recursion that hit the process limit)."""
    shims = home / ".local/share/mise/shims"
    shims.mkdir(parents=True)
    (shims / "jq").write_text("#!/bin/sh\necho shim\n")
    (shims / "jq").chmod(0o755)
    inner = home / "inner.sh"
    inner.write_text("#!/bin/sh\necho \"$PATH\"\n")
    inner.chmod(0o755)
    r = run_wrapper(home, json.dumps(INPUT), str(inner), env={"PATH": f"{shims}:/usr/bin:/bin"})
    assert r.stdout == "/usr/bin:/bin\n" and r.returncode == 0


def test_without_shims_keeps_every_other_path_entry():
    assert usage.without_shims("/a/mise/shims:/usr/bin::/x/.local/share/mise/shims/:/bin") == "/usr/bin::/bin"
    assert usage.without_shims("") == ""


def test_the_wrapper_without_a_command_only_records(home):
    r = run_wrapper(home, json.dumps(INPUT))
    assert r.stdout == "" and r.returncode == 0 and snap(home, "claude_c")["seven_day_pct"] == 97


def test_status_of_a_snapshot(home):
    fresh = {"at": NOW - 60, "seven_day_pct": 40, "seven_day_resets_at": str(NOW + 3600)}
    assert usage.status(fresh, NOW) == ("fresh", 40)
    old = {**fresh, "at": NOW - 7 * 3600}
    assert usage.status(old, NOW) == ("stale", 40)
    reset = {**fresh, "at": NOW - 7 * 86400, "seven_day_resets_at": str(NOW - 10)}
    assert usage.status(reset, NOW) == ("reset", 0)          # the week it measured is over
    assert usage.status(None, NOW) == ("none", None)


def test_hk_usage_lists_every_profile_of_the_config(home, write_config, capsys, monkeypatch):
    write_config(f'''
[[session]]
name = "sess-b"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_b" }}
projects = []
[[session]]
name = "sess-c"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_c" }}
projects = []
[[session]]
name = "sandbox"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_c" }}
projects = []
''')
    monkeypatch.setattr(usage.time, "time", lambda: NOW)
    usage.record(INPUT, str(home / ".claude_c"), now=NOW - 30)
    assert cli.main(["usage"]) == 0
    out = capsys.readouterr().out
    lines = {ln.split()[0]: ln for ln in out.splitlines()[1:]}
    assert set(lines) == {"claude_b", "claude_c"}
    assert "sess-c, sandbox" in lines["claude_c"] and "97%" in lines["claude_c"] and "fresh" in lines["claude_c"]
    assert "none" in lines["claude_b"]
    assert cli.main(["usage", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert {r["profile"]: r["state"] for r in rows} == {"claude_b": "none", "claude_c": "fresh"}
    assert next(r for r in rows if r["profile"] == "claude_c")["sessions"] == ["sess-c", "sandbox"]


def test_the_wrapper_runs_with_a_bare_python(home):
    """It must not import herdr_kit's package (startup on every status line refresh)."""
    src = (ROOT / "lib" / "herdr_kit" / "usage.py").read_text()
    assert "from . import" not in src and "import herdr_kit" not in src
    assert sys.version_info >= (3, 11)


def test_import_without_a_stdin(home):
    """A detached process may have no fd 0: importing usage (and so handoff) must not touch sys.stdin."""
    r = subprocess.run([sys.executable, "-c", "import sys; sys.stdin = None; sys.path.insert(0, %r); "
                        "import herdr_kit.usage, herdr_kit.handoff; print('ok')" % str(ROOT / "lib")],
                       capture_output=True, text=True, timeout=30)
    assert r.stdout == "ok\n", r.stderr


def test_hk_usage_survives_a_reset_time_it_cannot_read(home, write_config, capsys):
    write_config(f'[[session]]\nname = "s"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_c" }}\nprojects = []\n')
    d = home / ".local/state/herdr-kit/usage"
    d.mkdir(parents=True)
    (d / "claude_c.json").write_text(json.dumps({"profile": "claude_c", "at": 1, "seven_day_pct": 50,
                                                 "seven_day_resets_at": "2026-10-20T10:00:00Z",
                                                 "five_hour_pct": 9, "five_hour_resets_at": "soon"}))
    assert cli.main(["usage"]) == 0
    assert "50%" in capsys.readouterr().out


def test_the_five_hour_figure_resets_too(home):
    s = {"at": NOW - 60, "seven_day_pct": 40, "seven_day_resets_at": str(NOW + 86400),
         "five_hour_pct": 80, "five_hour_resets_at": str(NOW - 1)}
    assert usage.five_hour(s, NOW) == 0
    assert usage.five_hour({**s, "five_hour_resets_at": str(NOW + 60)}, NOW) == 80
    assert usage.five_hour(None, NOW) is None


# --- the probe: one minimal `claude -p` in a profile, outside Herdr (2026-10-14) ----------------------------

EVENT = {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "unifiedWindows": {
    "five_hour": {"utilization": 0.13, "resetsAt": 1792026000},
    "seven_day": {"utilization": 0.24, "resetsAt": 1792386000}}}}


class Run:
    def __init__(self, lines=(), rc=0, exc=None):
        self.lines, self.rc, self.exc, self.calls = lines, rc, exc, []

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        if self.exc:
            raise self.exc
        return subprocess.CompletedProcess(argv, self.rc, "\n".join(json.dumps(x) for x in self.lines) + "\n", "")


def test_probe_writes_the_snapshot_from_the_rate_limit_event(home, monkeypatch):
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")
    run = Run([{"type": "system", "subtype": "init"}, EVENT, {"type": "result", "subtype": "success"}])
    snap = usage.probe(str(home / ".claude_b"), run=run, now=NOW)
    assert snap == {"profile": "claude_b", "at": NOW, "seven_day_pct": 24, "seven_day_resets_at": "1792386000",
                    "five_hour_pct": 13, "five_hour_resets_at": "1792026000"}
    assert usage.read("claude_b") == snap
    argv, kw = run.calls[0]
    assert "--no-session-persistence" in argv and argv[argv.index("--output-format") + 1] == "stream-json"
    assert kw["env"]["CLAUDE_CONFIG_DIR"] == str(home / ".claude_b")
    assert not [k for k in kw["env"] if k.startswith("HERDR_")]


@pytest.mark.parametrize("run", [Run([{"type": "result"}]), Run([EVENT], rc=1),
                                 Run(exc=subprocess.TimeoutExpired("claude", 1)), Run(exc=OSError("no claude"))])
def test_a_probe_without_a_figure_writes_nothing(home, run):
    assert usage.probe(str(home / ".claude_b"), run=run, now=NOW) is None
    assert usage.read("claude_b") is None


def test_hk_usage_probe(home, write_config, monkeypatch, capsys):
    write_config(f'''
[[session]]
name = "a"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_a" }}
projects = []
[[session]]
name = "b"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_b" }}
projects = []
''')
    usage.record(INPUT, str(home / ".claude_a"))                 # fresh: not probed by a bare --probe
    probed = []
    monkeypatch.setattr(usage, "probe", lambda cdir, **kw: probed.append(cdir))
    assert cli.main(["usage", "--probe"]) == 0
    assert probed == [str(home / ".claude_b")]
    probed.clear()
    assert cli.main(["usage", "--probe", "claude_a"]) == 0
    assert probed == [str(home / ".claude_a")]
