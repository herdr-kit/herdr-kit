# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Keeping a repository's rules tree current: fetch `origin/<default>`, ask the acceptance command about the open
PRs that change overlay paths, build a new generation when the base or the accepted set changed (or the tree was
changed outside herdr-kit), report every new overlay to HQ (inbox) and the user (a desktop notification), then flip.

A failure leaves `current` as it is and is logged, shown by `hk rules status` and warned by `hk doctor`: never a
silent fallback. Nothing here moves the main checkout: `git fetch` updates only the remote-tracking branch, and a
PR's head is fetched without writing a ref."""
import fcntl
import json
import re
import shlex
import subprocess
import tarfile
from datetime import datetime, timedelta, timezone

from .. import config
from . import check, tree, verdicts

KEEP = timedelta(hours=24)
GEN = re.compile(r"\d{8}T\d{6}-[0-9a-f]{7}-")
SENDER = "herdr-kit rules"


class RefreshError(Exception):
    pass


def gh_json(args):
    r = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RefreshError(f"gh {' '.join(args[:2])} failed: {r.stderr.strip()[:200]}")
    return json.loads(r.stdout)


def run_command(argv):
    try:
        return subprocess.run(argv, capture_output=True, timeout=20).returncode
    except (OSError, subprocess.TimeoutExpired):
        return 1


def hq_address(cfg, pool=None):
    """`<session>/<agent>` of the coordinator (of `pool`, with several pools: the one that runs it), or None."""
    hq = cfg.project(config.hq_project_name(pool or config.DEFAULT_POOL))
    if hq is None or not hq.agents:
        return None
    sess = next((s for s in cfg.sessions if hq.name in s.projects), None)
    return f"{sess.name}/{hq.agents[0]}" if sess else None


def hq_addresses(cfg, repo=None, session=None):
    """Who a rules report is mailed to. One pool: the one HQ, as before. Several: the coordinator of each pool the report
    concerns (a pool never wakes another pool's HQ): the pool of `session`, or the pools that run a project in `repo`;
    nobody when neither names a pool."""
    from .. import pools
    from .config import repo_for
    if not pools.multi(cfg):
        return [a for a in (hq_address(cfg),) if a]
    if session is not None:
        wanted = {pools.pool_of(cfg, session)} - {None}
    elif repo is not None:
        wanted = {pools.pool_of(cfg, s.name) for s in cfg.sessions for p in cfg.session_projects(s)
                  if not p.builtin and (r := repo_for(cfg, p.path)) is not None and r.name == repo.name} - {None}
    else:
        wanted = set()
    return [a for a in (hq_address(cfg, q.name) for q in cfg.pools if q.name in wanted) if a]


def default_notify(cfg, repo=None, session=None):
    def notify(text):
        from .. import compact, inbox
        for addr in hq_addresses(cfg, repo, session):
            try:
                inbox.send(addr, text, sender=SENDER, wake=True, system=True)
            except inbox.InboxError:
                pass
        compact.alarm(None, text)
    return notify


def _read(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def _write(path, data):
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, indent=1) + "\n")
    tmp.replace(path)


def _default_branch(repo):
    out = tree._git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    return out.strip().split("/", 1)[1] if out and "/" in out.strip() else "main"


def _accepted(repo, prs, run_accept, root):
    """[Overlay] of the open PRs accepted on their head (or still on the sha accepted before), and status notes."""
    match = tree.matcher(repo.overlay_paths())
    cmd = shlex.split(repo.accepted[len("command:"):]) if repo.accepted else []
    remembered = _read(root / "accepted.json", {})

    def ok(sha):
        return bool(cmd) and bool(verdicts.HEX40.fullmatch(sha or "")) and run_accept(
            [*cmd, str(repo.path), str(n), sha]) == 0

    out, keep, notes = [], {}, []
    for pr in sorted(prs, key=lambda p: p["number"]):
        n, head = pr["number"], pr.get("headRefOid") or ""
        files = [f.get("path", "") for f in pr.get("files") or []]
        if not any(match(f) for f in files):
            continue
        old = remembered.get(str(n))
        if ok(head):
            sha = head
        elif old and old != head and ok(old):
            sha = old
            notes.append(f"#{n} accepted at {old[:7]}, head moved")
        else:
            continue
        keep[str(n)] = sha
        out.append(tree.Overlay(n, sha, tuple(files), False))
    _write(root / "accepted.json", keep)
    return out, notes


def _in_use(gen, since):
    """True when a session's loaded-files log of the last day names a file of `gen`."""
    prefix = str(gen) + "/"
    for log in (config.state_dir() / "rules" / "loaded").glob("*.jsonl"):
        try:
            lines = log.read_text().splitlines()
        except OSError:
            continue
        for raw in lines:
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            if str(e.get("path", "")).startswith(prefix) and e.get("t", 0) >= since.timestamp():
                return True
    return False


def _cleanup(repo, now):
    """Archive and remove generations older than KEEP that no session uses (its instructions log, or a running
    process's `--settings`), with their launch files; sweep half-built generations (no manifest)."""
    from . import launch
    root, cur = tree.rules_root(repo), tree.current(repo)
    archive = config.state_dir() / "archive" / "rules"
    live = None
    for man in sorted((root / "manifests").glob("*.json")):
        gen = root / man.stem
        if gen == cur or not gen.is_dir():
            continue
        built = datetime.fromisoformat(_read(man, {}).get("built_at", now.isoformat()))
        if now - built <= KEEP or _in_use(gen, now - KEEP):
            continue
        live = launch.live_generations() if live is None else live
        if (repo.name, gen.name) in live:
            continue
        archive.mkdir(parents=True, exist_ok=True)
        with tarfile.open(archive / f"{repo.name}-{gen.name}.tgz", "w:gz") as t:
            t.add(gen, arcname=gen.name)
            t.add(man, arcname=f"{gen.name}.manifest.json")
            launched = launch.launch_dirs(repo, gen.name)
            for d in launched:
                t.add(d, arcname=f"launch/{d.name}")
        launch.remove(gen)
        for d in launched:
            launch.remove(d)
        man.unlink()
    for d in root.iterdir():
        if GEN.match(d.name) and d.is_dir() and d != cur and not (root / "manifests" / f"{d.name}.json").exists():
            launch.remove(d)


def _requested(man):
    return sorted((o["pr"], o["sha"]) for o in man["overlays"] + man["skipped"] if o["pr"])


def _same(a, b):
    """Two manifests that give a session the same files and the same report (the base aside)."""
    def key(m):
        return (m["digests"], m["overlays"], [(s["pr"], s["sha"] if s["pr"] else None, s["reason"])
                                              for s in m["skipped"]])
    return key(a) == key(b)


def _last(root, now, error, notes):
    prev = _read(root / "last.json", {})
    ok_at = now.isoformat() if error is None else prev.get("ok_at")
    _write(root / "last.json", {"at": now.isoformat(), "ok_at": ok_at, "error": error, "notes": notes})


def last_refresh(repo):
    """(last attempt, last success) as datetimes, from last.json, or the current generation's build time."""
    last = _read(tree.rules_root(repo) / "last.json", {})
    cur = tree.current(repo)
    built = tree.manifest(cur).get("built_at") if cur else None

    def at(v):
        return datetime.fromisoformat(v) if v else None
    return at(last.get("at") or built), at(last.get("ok_at") or built)


def refresh(cfg, repo, gh=gh_json, run_accept=run_command, notify=None, now=None, name=None):
    """One repository's refresh, under its lock (the daemon, `hk start`, a compact and `hk rules refresh` can meet)."""
    root = tree.rules_root(repo)
    root.mkdir(parents=True, exist_ok=True)
    with open(root / ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _refresh(cfg, repo, gh, run_accept, notify, now, name)


def _refresh(cfg, repo, gh, run_accept, notify, now, name):
    now = now or datetime.now(timezone.utc)
    notify = notify or default_notify(cfg, repo=repo)
    root = tree.rules_root(repo)
    res = {"repo": repo.name, "changed": False, "base": None, "overlays": [], "skipped": [], "error": None}
    notes = []
    try:
        default = _default_branch(repo)
        if tree._git(repo, "fetch", "-q", "--no-tags", "origin",
                     f"+refs/heads/{default}:refs/remotes/origin/{default}") is None:
            raise RefreshError(f"git fetch origin {default} failed")
        base = (tree._git(repo, "rev-parse", f"refs/remotes/origin/{default}") or "").strip()
        overlays = []
        label = name or repo.name
        if repo.overlay_paths():
            label = name = name or verdicts.owner_repo(repo.path)
            prs = gh(["pr", "list", "-R", name, "--state", "open", "--json", "number,headRefOid,files",
                      "--limit", "100"])
            overlays, notes = _accepted(repo, prs, run_accept, root)
            if overlays and tree._git(repo, "fetch", "-q", "--no-tags", "origin",
                                      *[f"+refs/pull/{o.pr}/head" for o in overlays]) is None:
                raise RefreshError("git fetch of the accepted PRs failed")
        cur = tree.current(repo)
        tampered = tree.verify(repo) if cur else []
        if cur and not tampered:
            man = tree.manifest(cur)
            if man["base"] == base and _requested(man) == sorted((o.pr, o.sha) for o in overlays):
                res.update(base=base, overlays=man["overlays"], skipped=man["skipped"])
                _last(root, now, None, notes)
                _cleanup(repo, now)
                return res
        gen = tree.build(repo, base, overlays, now)
        man = tree.manifest(gen)
        if cur and not tampered and _same(man, tree.manifest(cur)):
            # a new base (a merge elsewhere) that gives the same files: the generation in force stays, so sessions
            # are not restarted and no launch files are written for nothing
            from . import launch
            launch.remove(gen)
            (root / "manifests" / f"{gen.name}.json").unlink()
            kept = {**tree.manifest(cur), "base": base, "skipped": man["skipped"]}
            _write(root / "manifests" / f"{cur.name}.json", kept)
            res.update(base=base, overlays=kept["overlays"], skipped=kept["skipped"])
            _last(root, now, None, notes)
            _cleanup(repo, now)
            return res
        if tampered:
            notify(f"rules: {label}: the rules tree was changed outside herdr-kit ({', '.join(tampered)}); "
                   f"rebuilt from {base[:7]}")
        reported = {tuple(x) for x in _read(root / "reported.json", [])}
        for o in man["overlays"]:
            if (o["pr"], o["sha"]) not in reported:
                notify(f"rules: {label} #{o['pr']} at {o['sha'][:7]} now overlays the rules in force before "
                       f"merge: {', '.join(o['files'])}")
                reported.add((o["pr"], o["sha"]))
        _write(root / "reported.json", sorted(reported))
        tree.flip(repo, gen)
        res.update(changed=True, base=base, overlays=man["overlays"], skipped=man["skipped"])
        _last(root, now, None, notes)
        _cleanup(repo, now)
    except (RefreshError, ValueError, KeyError, OSError, subprocess.TimeoutExpired) as e:
        res["error"] = str(e) or type(e).__name__
        _last(root, now, res["error"], notes)
        with open(root / "refresh.log", "a") as f:
            f.write(json.dumps({"at": now.isoformat(), "error": res["error"]}) + "\n")
    return res


def status(cfg):
    rows = []
    for repo in cfg.rules:
        cur = tree.current(repo)
        man = tree.manifest(cur) if cur else {}
        last = _read(tree.rules_root(repo) / "last.json", {})
        rows.append({"repo": repo.name, "path": str(repo.path), "current": str(cur) if cur else None,
                     "base": man.get("base"), "built_at": man.get("built_at"), "overlays": man.get("overlays", []),
                     "skipped": man.get("skipped", []), "notes": last.get("notes", []), "error": last.get("error"),
                     "text_from": repo.text_from, "guards_from": repo.guards_from,
                     "sessions_on_old": check.sessions_on_old(repo, cur)})
    return rows


def refresh_all(cfg, due_only, now=None):
    now = now or datetime.now(timezone.utc)
    out = []
    for repo in cfg.rules:
        tried, _ok = last_refresh(repo)
        if due_only and tried and now - tried < timedelta(minutes=cfg.rules_refresh_minutes):
            continue
        out.append(refresh(cfg, repo, now=now))
    return out


def render(rows, count_only=False):
    """`count_only`: the sessions on an older generation are counted, not named (a caller behind a pool wall)."""
    if not rows:
        return "no [[rules.repo]] in config.toml"
    lines = []
    for r in rows:
        head = f"{r['repo']}: " + (f"base {r['base'][:7]}, built {r['built_at']}" if r["base"] else "no rules tree yet")
        lines.append(head + f" (text {r['text_from']}, guards {r['guards_from']})")
        for o in r["overlays"]:
            lines.append(f"  overlay #{o['pr']} at {o['sha'][:7]}: {', '.join(o['files'])}")
        for s in r["skipped"]:
            lines.append(f"  skipped {'#' + str(s['pr']) if s['pr'] else 'base'} at {s['sha'][:7]}: {s['reason']}")
        lines += [f"  {n}" for n in r["notes"]]
        if r["sessions_on_old"]:
            lines.append("  sessions on an older generation: "
                         + (str(len(r["sessions_on_old"])) if count_only else ", ".join(r["sessions_on_old"])))
        if r["error"]:
            lines.append(f"  last refresh failed: {r['error']}")
    return "\n".join(lines)
