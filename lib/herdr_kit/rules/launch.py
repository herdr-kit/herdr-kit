# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""How a session of a managed repository starts from its rules tree: it still starts in its
checkout, with

  --setting-sources user,local          the checkout's own CLAUDE.md, settings.json, skills and agents stay out
  --settings <launch>/settings.json     the tree's settings.json with hooks forced on, the variable that loads the
                                        added directory's CLAUDE.md, and $CLAUDE_PROJECT_DIR hooks pointing at the
                                        generation (herdr agent start cannot set a variable); without the
                                        marketplaces the profile already has (`profile_marketplaces`):
                                        <launch> is launch/<gen>, or launch/<gen>+<digest> where some are left out
  --add-dir=<rules>/current             the tree's CLAUDE.md, which follows `current` at /compact and /clear
  --plugin-dir <launch>/plugin          copies of the tree's skills, agents, commands and .mcp.json (a plugin of
                                        symlinks loads nothing); called by their old names

The tree's CLAUDE.md imports files outside the checkout, which Claude Code asks about once per profile and project
("Allow external CLAUDE.md file imports?", default No): a start into a profile that never answered it would stop
there, so the start records the answer in that profile first (`approve_start`). It records there too that the rules
folder is trusted: Claude Code asks about the added directory ("Adding a new directory", default No, exit) at every
start into a profile that does not trust it or a parent of it.

The settings file and the plugin belong to one generation and are read once at start, so a session's guards are
the generation named in its `--settings`; `guard_tick` restarts an idle session on an older one and tells a busy
one."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from .. import config
from . import tree
from .config import repo_for

ENV = {"CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD": "1"}
COMPONENTS = (".claude/skills", ".claude/agents", ".claude/commands", ".mcp.json")
PROJECT_DIR = re.compile(r"\$(?:\{CLAUDE_PROJECT_DIR\}|CLAUDE_PROJECT_DIR(?![A-Za-z0-9_]))")
RULES_FLAGS = ("--settings", "--add-dir", "--plugin-dir")
IMPORTS = {"hasClaudeMdExternalIncludesApproved": True, "hasClaudeMdExternalIncludesWarningShown": True}
TRUST = {"hasTrustDialogAccepted": True}
GUARD_EVERY = 300
RESTART_COOLDOWN = 1800


def _launch_dir(repo, gen, have=()):
    """The launch directory of a generation for a profile with the marketplaces `have`. Profiles differ in what they
    have and a running session's files stay where it started, so each set left out has a directory of its own."""
    left = sorted(set(_marketplaces(_tree_settings(gen))) & set(have))
    name = f"{gen.name}+{hashlib.sha256(json.dumps(left).encode()).hexdigest()[:8]}" if left else gen.name
    return tree.rules_root(repo) / "launch" / name


def launch_dirs(repo, generation):
    """Every launch directory of the generation named `generation`."""
    base = tree.rules_root(repo) / "launch"
    return sorted(d for d in base.glob(f"{generation}*") if d.name.partition("+")[0] == generation)


def _log(repo, text):
    root = tree.rules_root(repo)
    root.mkdir(parents=True, exist_ok=True)
    with open(root / "launch.log", "a") as f:
        f.write(json.dumps({"at": time.time(), "repo": repo.name, "what": text}) + "\n")


def profile_marketplaces(cdir=None):
    """Names of the marketplaces the Claude profile at `cdir` (None: ~/.claude) declares in its settings or has
    registered. A file that cannot be read names none."""
    cdir = Path(cdir) if cdir is not None else config.home() / ".claude"
    names = set()
    for rel, key in (("settings.json", "extraKnownMarketplaces"), ("plugins/known_marketplaces.json", None)):
        try:
            data = json.loads((cdir / rel).read_text())
            found = data if key is None else data.get(key, {})
            names |= set(found) if isinstance(found, dict) else set()
        except (OSError, ValueError, AttributeError):
            continue
    return names


def _tree_settings(gen):
    try:
        data = json.loads((gen / ".claude" / "settings.json").read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _marketplaces(settings):
    markets = settings.get("extraKnownMarketplaces")
    return markets if isinstance(markets, dict) else {}


def _settings(gen, have=()):
    """The launch settings of a generation. A marketplace named in `have` is left out: a --settings file wins over
    the profile's own entry, so a tree that declares one without a `ref` would move a pinned marketplace to its
    default branch at every start. A marketplace the profile does not have stays, so it is still added."""
    data = _tree_settings(gen)
    markets = _marketplaces(data)
    new = {n: m for n, m in markets.items() if n not in have}
    if new != markets:
        data["extraKnownMarketplaces"] = new
    if "extraKnownMarketplaces" in data and not data["extraKnownMarketplaces"]:
        del data["extraKnownMarketplaces"]
    return _settings_with(gen, data)


def _settings_with(gen, data):
    """`data` (a settings.json) with hooks on, ENV added and every $CLAUDE_PROJECT_DIR in a hook command (also
    quoted, braced or mid-command) replaced by the generation's path."""
    if not isinstance(data, dict):
        data = {}
    data["disableAllHooks"] = False
    data["env"] = {**(data.get("env") if isinstance(data.get("env"), dict) else {}), **ENV}
    for matchers in (data.get("hooks") or {}).values():
        for m in matchers if isinstance(matchers, list) else []:
            for h in m.get("hooks", []) if isinstance(m, dict) else []:
                if isinstance(h, dict) and isinstance(h.get("command"), str):
                    h["command"] = PROJECT_DIR.sub(lambda _mt: str(gen), h["command"])
    return data


def missing_hook_targets(gen, settings):
    """Paths in the generation that hook commands name but the tree does not hold (a script outside the tree's
    paths): such a hook fails with 127, which Claude Code does not treat as a block, so the guard is gone."""
    root = str(gen) + "/"
    out = []
    for matchers in (settings.get("hooks") or {}).values():
        for m in matchers if isinstance(matchers, list) else []:
            for h in m.get("hooks", []) if isinstance(m, dict) else []:
                cmd = (h.get("command") if isinstance(h, dict) else None) or ""
                cmd = cmd.replace(f'"{gen}"/', root)          # the quoted form "$CLAUDE_PROJECT_DIR"/x
                for word in re.findall(re.escape(root) + r"[^\s\"';|&]+", cmd):
                    if not os.path.exists(word) and word not in out:
                        out.append(word)
    return out


def _expected(repo, gen, have=()):
    """{relative path: (bytes, executable)} of a generation's launch directory."""
    files = {"settings.json": ((json.dumps(_settings(gen, have), indent=1) + "\n").encode(), False)}
    if not any((gen / c).exists() for c in COMPONENTS):
        return files
    files["plugin/.claude-plugin/plugin.json"] = ((json.dumps(
        {"name": repo.name, "version": "0.0.0", "description": f"the rules tree of {repo.name}"}) + "\n").encode(),
        False)
    for c in COMPONENTS:
        src = gen / c
        dest = "plugin/" + os.path.basename(c)
        if src.is_file():
            files[dest] = (src.read_bytes(), False)
        elif src.is_dir():
            for d, _subdirs, names in os.walk(src):
                for n in names:
                    p = Path(d) / n
                    if p.is_file() and not p.is_symlink():
                        files[f"{dest}/{p.relative_to(src).as_posix()}"] = (p.read_bytes(), os.access(p, os.X_OK))
    return files


def _on_disk(out):
    have = {}
    for d, _subdirs, names in os.walk(out):
        for n in names:
            p = Path(d) / n
            have[p.relative_to(out).as_posix()] = (p.read_bytes(), os.access(p, os.X_OK))
    return have


def remove(path):
    """rmtree of a read-only tree."""
    for d, _subdirs, _names in os.walk(path):
        os.chmod(d, 0o755)
    shutil.rmtree(path, ignore_errors=True)


def prepare(repo, gen, have=()):
    """(settings file, plugin dir or None) of a generation. The launch directory is read-only and checked against
    the generation on every start: a changed or missing file is written again. `have`: the profile's marketplaces."""
    out = _launch_dir(repo, gen, have)
    want = _expected(repo, gen, have)
    settings, plugin = out / "settings.json", out / "plugin"
    has_plugin = any(k.startswith("plugin/") for k in want)
    if out.is_dir() and _on_disk(out) == want:
        return settings, plugin if has_plugin else None
    if out.exists():
        _log(repo, f"launch files of {out.name} differ from the generation: written again")
    for name in sorted(set(_marketplaces(_tree_settings(gen))) & set(have)):
        _log(repo, f"marketplace {name} left to the profile's own entry (not in the launch settings of {gen.name})")
    for path in missing_hook_targets(gen, json.loads(want["settings.json"][0])):
        _log(repo, f"a hook names {path}, which the rules tree does not hold (add it to guard_paths)")
    tmp = tree.rules_root(repo) / "launch" / f".{out.name}.{os.getpid()}"
    remove(tmp)
    for rel, (data, executable) in want.items():
        dest = tmp / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        os.chmod(dest, 0o555 if executable else 0o444)
    for d, _subdirs, _names in os.walk(tmp, topdown=False):
        os.chmod(d, 0o555)
    old = tree.rules_root(repo) / "launch" / f".{out.name}.old.{os.getpid()}"
    try:
        if out.exists():
            os.rename(out, old)
        os.rename(tmp, out)
    except OSError:              # another start wrote it first
        pass
    remove(tmp)
    remove(old)
    return settings, plugin if has_plugin else None


def approve_start(repo, cdir, path):
    """Record in profile `cdir` the answers a rules start would otherwise stop at, the owner having put the repository
    under [rules]: that the checkout of `repo` (and `path`, a cwd inside it) may import files outside itself (the
    tree's CLAUDE.md does), and that the rules folder of `repo` is trusted (the start adds `<folder>/current`, and
    Claude Code asks "Adding a new directory", default No, exit, with an answer for that session only; a trusted
    parent covers every generation). The folder is recorded as written and resolved. Only a missing answer is written,
    in one update (handoff.update_profile: under the profile's lock, a backup first); a profile that cannot be read or
    stays locked is logged and left alone, and the start goes on (its agent then meets the dialogs, as before)."""
    from .. import handoff
    f = handoff.profile_file(cdir)
    root = tree.rules_root(repo)
    added = {}

    def change(data):
        projects = data.setdefault("projects", {})
        for kind, keys, wanted in (("imports", (str(repo.path), str(path)), IMPORTS),
                                   ("trust", (str(root), os.path.realpath(root)), TRUST)):
            added[kind] = [x for x in dict.fromkeys(keys)
                           if any((projects.get(x) or {}).get(k) is not v for k, v in wanted.items())]
            for x in added[kind]:
                projects.setdefault(x, {}).update(wanted)
        return added["imports"] + added["trust"]
    try:
        handoff.update_profile(f, change, time.strftime("%Y%m%dT%H%M%S"))
    except (OSError, ValueError) as err:
        _log(repo, f"external imports not approved and rules folder not trusted in {f}: {err}")
        return
    if added.get("imports"):
        _log(repo, f"external imports approved in {f} for {', '.join(added['imports'])}")
    if added.get("trust"):
        _log(repo, f"rules folder trusted in {f}: {', '.join(added['trust'])}")


def flags_for(cfg, path, cdir=None):
    """Extra claude arguments for a session started in `path`: none for an unmanaged repository or a repository
    without a rules tree (that is logged, and shown by doctor and status). With `cdir` (the Claude profile it starts
    in), the answers the start needs are recorded there first (approve_start)."""
    repo = repo_for(cfg, path) if cfg is not None and path else None
    if repo is None:
        return []
    gen = tree.current(repo)
    if gen is None:
        _log(repo, "no rules tree yet: started without the rules flags")
        return []
    if cdir is not None:
        approve_start(repo, cdir, path)
    settings, plugin = prepare(repo, gen, profile_marketplaces(cdir))
    args = ["--setting-sources", "user,local", "--settings", str(settings),
            f"--add-dir={tree.rules_root(repo) / 'current'}"]
    return args + (["--plugin-dir", str(plugin)] if plugin else [])


def _in_rules(value):
    return os.path.realpath(value).startswith(os.path.realpath(config.state_dir() / "rules") + "/") or \
        os.path.abspath(value).startswith(str(config.state_dir() / "rules") + "/")


def refresh_flags(cfg, path, args, cdir=None):
    """`args` (a restart's argv after `claude`) with the rules flags of an older generation replaced by the
    current ones, before the resume flag; `cdir` as for flags_for."""
    out, i, had = [], 0, False
    while i < len(args):
        a = args[i]
        name, eq, value = a.partition("=")
        if name in RULES_FLAGS:
            v = value if eq else (args[i + 1] if i + 1 < len(args) else "")
            if _in_rules(v):
                had, i = True, i + (1 if eq else 2)
                continue
        out.append(a)
        i += 1
    if had and "--setting-sources" in out:
        k = out.index("--setting-sources")
        del out[k:k + 2]
    k = next((j for j, a in enumerate(out) if a.split("=", 1)[0] in ("--resume", "--continue", "-r", "-c")), len(out))
    return out[:k] + flags_for(cfg, path, cdir) + out[k:]


def _ps():
    try:
        return subprocess.run(["ps", "-axww", "-o", "args="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def live_generations():
    """{(repo name, generation)} named by the `--settings` of any running process."""
    root = re.escape(str(config.state_dir() / "rules") + "/")
    pat = re.compile(root + r"([^/\s]+)/launch/([^/\s+]+)(?:\+[^/\s]+)?/settings\.json")
    return {m.groups() for line in _ps().splitlines() for m in pat.finditer(line)}


def _guards(repo, gen_name):
    """Digests of the guard files of a generation, from its manifest; None when it is gone."""
    try:
        man = json.loads((tree.rules_root(repo) / "manifests" / f"{gen_name}.json").read_text())
    except (OSError, ValueError):
        return None
    match = tree.matcher(repo.guard_paths)
    return {p: d for p, d in man.get("digests", {}).items() if match(p)}


def generation_of(argv):
    """(repo name, generation) from a claude process's `--settings <state>/rules/<repo>/launch/<gen>/settings.json`."""
    root = str(config.state_dir() / "rules") + "/"
    for i, a in enumerate(argv):
        name, eq, value = a.partition("=")
        if name == "--settings":
            v = value if eq else (argv[i + 1] if i + 1 < len(argv) else "")
            if v.startswith(root):
                parts = v[len(root):].split("/")
                if len(parts) == 4 and parts[1] == "launch" and parts[3] == "settings.json":
                    return parts[0], parts[2].partition("+")[0]
    return None


def _argv_of(session, pane):
    from .. import restart
    proc = restart.claude_process(session, pane)
    return proc.get("argv") if proc else None


def _cwd_of(session, pane):
    from .. import restart
    proc = restart.claude_process(session, pane)
    return proc.get("cwd") if proc else None


def _spawn(args):
    subprocess.Popen([config.hk_binary(), *args], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True, env=config.daemon_child_env())


def _tell(session, agent, text):
    from .. import inbox
    try:
        inbox.send(f"{session}/{agent}", text, sender="herdr-kit rules", system=True)
    except inbox.InboxError:
        pass


def _guards_state():
    try:
        return json.loads((config.state_dir() / "rules" / "guards.json").read_text())
    except (OSError, ValueError):
        return {}


def without_flags():
    """The agents ("session/agent") the last guard tick found in a managed repository running without its rules
    flags (started or resumed outside herdr-kit's start paths)."""
    return list(_guards_state().get("_noflags", []))


def guards_stopped(cfg):
    """The stop record when a guard restart did not take (the breaker is open), else None."""
    stop = _guards_state().get("_stopped")
    if not stop:
        return None
    repo = next((r for r in cfg.rules if r.name == stop.get("repo")), None)
    cur = tree.current(repo) if repo else None
    return stop if cur is not None and cur.name == stop.get("gen") else None


def _notify(cfg, text, session=None):
    from . import refresh
    refresh.default_notify(cfg, session=session)(text)


RESTART_ACTS = {"restart_prepare": "running", "restarted": "done", "restart_failed": "done",
                "restart_stopped": "declined", "restart_aborted_background": "declined"}


def _restart_outcome(session, agent, since, tail=2 << 20):
    """What `hk restart` did with `agent` since `since`, from the compact log: None (it never acted: refused before
    the prepare prompt), "running", "declined" (stopped before /exit: no READY, DEFER, background work) or "done"
    (restarted, or failed after /exit)."""
    from .. import compact
    try:
        with open(compact.log_path(), "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - tail))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    got = None
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if (isinstance(e, dict) and e.get("kind") == "restart" and e.get("session") == session
                and e.get("agent") == agent and e.get("action") in RESTART_ACTS
                and (compact.ts_of(e.get("at")) or 0) >= since):
            got = RESTART_ACTS[e["action"]]
    return got


def guard_tick(cfg, agents_by_session, argv_of=_argv_of, spawn=_spawn, tell=_tell, now=None, notify=None,
               outcome=_restart_outcome, cwd_of=_cwd_of):
    """Sessions whose guards (their `--settings` generation) differ from `current`: an idle one is restarted
    (`hk restart`, which refuses a held, busy or recently active agent), at most one per tick and once per
    cooldown; a busy one is told once per generation. A restart that ran (the compact log says so) and has not put
    its agent on the current generation stops every further restart for that generation (a guard that breaks
    starts must not spread), with a report; one still running is waited for, up to the cooldown. A restart that
    `hk restart` refused, or that the agent declined, is tried again after the cooldown and stops nothing. A session
    in a managed repository that runs without the rules flags at all (resumed by hand) counts as one on older
    guards: `hk restart` puts the flags on. A repository with `guard_restarts = false` gets neither the restart nor
    the notice; its sessions without flags are still listed."""
    now = time.time() if now is None else now
    state_path = config.state_dir() / "rules" / "guards.json"
    st = _guards_state()
    current = {r.name: tree.current(r) for r in cfg.rules}
    repos = {r.name: r for r in cfg.rules}
    pending = st.pop("_pending", None)
    got = outcome(pending["session"], pending["agent"], pending["at"]) if pending else None
    if pending and (now - pending["at"] < GUARD_EVERY or (got == "running" and now - pending["at"] < RESTART_COOLDOWN)):
        st["_pending"] = pending
    elif pending and got in ("done", "running"):  # refused before acting, or declined by the agent: nothing to judge
        ag = next((a for a in agents_by_session.get(pending["session"], []) if a.get("name") == pending["agent"]),
                  None)
        found = generation_of(argv_of(pending["session"], ag.get("pane_id")) or []) if ag else None
        if found != (pending["repo"], pending["gen"]):
            st["_stopped"] = {**pending, "at": now}
            (notify or (lambda text: _notify(cfg, text, pending["session"])))(
                f"herdr-kit rules: {pending['session']}/{pending['agent']} is not on the guards of "
                f"{pending['repo']} {pending['gen']} after its restart; restarts for rules guards are stopped "
                "until a new generation (hk restart log, hk doctor)")
    stop = st.get("_stopped")
    if stop and current.get(stop.get("repo")) is not None and current[stop["repo"]].name == stop.get("gen"):
        st.pop("_noflags", None)      # nothing was scanned: doctor shows the open breaker, not an old list
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(st))
        return
    st.pop("_stopped", None)
    restarted = "_pending" in st
    noflags = []
    for session, agents in agents_by_session.items():
        for ag in agents:
            name = ag.get("name")
            argv = argv_of(session, ag.get("pane_id")) if name else None
            found = generation_of(argv or [])
            if not found and argv:
                repo = repo_for(cfg, ag.get("cwd") or cwd_of(session, ag.get("pane_id")) or "")
                found = (repo.name, None) if repo is not None else None
            if not found or found[0] not in current or current[found[0]] is None:
                continue
            if found[1] == current[found[0]].name:
                continue
            key = f"{session}/{name}"
            if found[1] is None:
                noflags.append(key)
            if not repos[found[0]].guard_restarts:      # the operator moves these one by one: doctor still lists them
                continue
            if found[1] is not None:
                old = _guards(repos[found[0]], found[1])
                if old is not None and old == _guards(repos[found[0]], current[found[0]].name):
                    continue            # a newer generation with the same guards (text or base only)
            seen = st.get(key, {})
            if ag.get("agent_status") in ("idle", "done"):
                last = seen.get("restart_at")
                if restarted or (last is not None and now - last < RESTART_COOLDOWN):
                    continue
                spawn(["restart", name, "--session", session, "--reason", "rules-guards", "--outside-window",
                       "rules-guards"])
                st[key] = {**seen, "restart_at": now}
                st["_pending"] = {"session": session, "agent": name, "repo": found[0],
                                  "gen": current[found[0]].name, "at": now}
                restarted = True
            elif seen.get("told") != current[found[0]].name:
                runs = (f"was started without the rules tree of {found[0]}" if found[1] is None else
                        f"runs older guards of {found[0]} (generation {found[1]})")
                tell(session, name, f"herdr-kit rules: this session {runs}; the rules in force are "
                     f"{current[found[0]].name}. They take effect when the session restarts; herdr-kit restarts it "
                     "when it is idle.")
                st[key] = {**seen, "told": current[found[0]].name}
    st["_noflags"] = noflags
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(st))
