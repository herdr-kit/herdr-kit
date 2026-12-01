# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Private catalog of subagent definitions (`<config_dir>/agents.toml`).

Each `[[agent]]` has a name, a description and a prompt body (`template:<name>` from the shipped
templates, or a file under `<config_dir>/agents/`); each `[[target]]` lists the agents rendered for one
project directory. Loading validates everything and reports every problem at once."""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import config
from .reconcile import ROOT

CATALOG_FILE = "agents.toml"
TEMPLATES = ROOT / "templates" / "agents"
MEMORIES = ("user", "project", "local")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
AGENT_KEYS = {"name", "description", "prompt", "model", "effort", "tools", "skills", "memory", "omit_claude_md",
              "read_only", "spawn_only", "disallowed_tools", "run_commands", "git_roots", "git_repos", "review_scope", "fetch_urls",
              "gh_wrapper"}
WRITE_TOOLS = ("Edit", "Write", "NotebookEdit")     # what `read_only` takes away (disallowedTools)
# The only tools a `read_only` agent may list (and it must list them: without `tools` it inherits every tool,
# Monitor, PowerShell, WebFetch, SendMessage and MCP tools among them). Agent needs `spawn_only`.
READ_ONLY_TOOLS = ("Read", "Grep", "Glob", "Bash", "Agent")
TARGET_KEYS = {"name", "dir", "agents", "direct", "user"}
# Claude Code's own subagent types: a catalog agent of that name would shadow or collide with them.
BUILTIN_AGENTS = ("general-purpose", "Explore", "Plan", "statusline-setup", "claude-code-guide")


class CatalogError(Exception):
    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__("\n".join(self.errors))


@dataclass
class Agent:
    name: str
    description: str
    prompt: str
    model: str | None = None
    effort: str | None = None
    tools: tuple = ()
    skills: tuple = ()
    memory: str | None = None
    omit_claude_md: bool = False
    body: str = ""
    read_only: bool = False
    spawn_only: tuple = ()
    disallowed_tools: tuple = ()
    run_commands: tuple = ()
    git_roots: tuple = ()
    git_repos: tuple = ()
    review_scope: bool = False
    fetch_urls: tuple = ()
    gh_wrapper: bool = False


@dataclass
class Target:
    name: str
    dir: Path
    agents: tuple
    direct: bool = False
    user: bool = False     # dir is a Claude config dir (a profile): the files go to dir/agents, user scope


@dataclass
class Catalog:
    agents: dict = field(default_factory=dict)
    targets: list = field(default_factory=list)
    path: Path | None = None
    gh_tokens: dict = field(default_factory=dict)   # GitHub owner -> "keychain:<service>" (`hk agents gh`)


def path():
    return config.config_dir() / CATALOG_FILE


def _is_name(v):
    return isinstance(v, str) and bool(NAME_RE.fullmatch(v))


def _str_list(v):
    return isinstance(v, list) and all(isinstance(x, str) and x for x in v)


def _lists_tool(tools, name):
    """Whether `tools` grants `name`, bare or with a specifier (`Agent(a, b)`: Claude Code ignores the list in a
    subagent and grants the whole tool)."""
    return any(t == name or t.startswith(name + "(") for t in tools)


def _read_body(prompt, where, errors):
    if prompt.startswith("template:"):
        tname = prompt[len("template:"):]
        f = TEMPLATES / f"{tname}.md" if _is_name(tname) else None
        if f is None or not f.is_file():
            errors.append(f"{where}: unknown template {tname!r}")
            return None
    else:
        base = (config.config_dir() / "agents").resolve()
        f = (base / prompt).resolve()
        if base not in f.parents or not f.is_file():
            errors.append(f"{where}: prompt file {prompt!r} not found under {base}")
            return None
    try:
        return f.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        errors.append(f"{where}: cannot read prompt {prompt!r}: {e}")
        return None


def _load_agent(raw, seen, errors):
    if not isinstance(raw, dict):
        errors.append("agent: each [[agent]] must be a table")
        return None, None
    name = raw.get("name")
    where = f"agent {name!r}"
    for k in sorted(set(raw) - AGENT_KEYS):
        errors.append(f"{where}: unknown key {k}")
    if name in BUILTIN_AGENTS:
        errors.append(f"{where}: name is a Claude Code built-in subagent type")
    if not _is_name(name):
        errors.append(f"{where}: name must match {NAME_RE.pattern}")
    elif name in seen:
        errors.append(f"{where}: duplicate agent name")
    ok = _is_name(name) and name not in seen and name not in BUILTIN_AGENTS
    if ok:
        seen.add(name)
    desc, prompt = raw.get("description"), raw.get("prompt")
    if not (isinstance(desc, str) and desc.strip()):
        errors.append(f"{where}: description must be a non-empty string")
    body = None
    if not (isinstance(prompt, str) and prompt):
        errors.append(f"{where}: prompt must be 'template:<name>' or a file under the agents dir")
    else:
        body = _read_body(prompt, where, errors)
    vals = {}
    for f in ("model", "effort"):
        v = raw.get(f)
        problem = None if v is None or (f == "model" and v == "inherit") else config._model_problem(f, v)
        if problem:
            errors.append(f"{where}: {problem}")
        else:
            vals[f] = v
    mem = raw.get("memory")
    if mem is not None and mem not in MEMORIES:
        errors.append(f"{where}: memory = {mem!r}: use {', '.join(MEMORIES)}")
        mem = None
    for f in ("tools", "skills"):
        v = raw.get(f, [])
        if not _str_list(v):
            errors.append(f"{where}: {f} must be a list of strings")
            v = []
        vals[f] = tuple(v)
    omit = raw.get("omit_claude_md", False)
    if not isinstance(omit, bool):
        errors.append(f"{where}: omit_claude_md must be true or false")
        omit = False
    read_only = raw.get("read_only", False)
    if not isinstance(read_only, bool):
        errors.append(f"{where}: read_only must be true or false")
        read_only = False
    dis = raw.get("disallowed_tools", [])
    if not _str_list(dis):
        errors.append(f"{where}: disallowed_tools must be a list of strings")
        dis = []
    spawn = raw.get("spawn_only", [])
    if not (isinstance(spawn, list) and all(_is_name(x) for x in spawn)):
        errors.append(f"{where}: spawn_only must be a list of catalog agent names")
        spawn = []
    runs = raw.get("run_commands", [])
    if not _str_list(runs):
        errors.append(f"{where}: run_commands must be a list of command prefixes")
        runs = []
    elif runs and not read_only:
        errors.append(f"{where}: run_commands is allowed only with read_only = true")
    else:
        from .agentguard import prefix_problem
        for r in runs:
            why = prefix_problem(r)
            if why:
                errors.append(f"{where}: run_commands {r!r}: {why}")
    git = {}
    for key in ("git_roots", "git_repos"):
        v = raw.get(key, [])
        if not _str_list(v) or not all(os.path.isabs(os.path.expanduser(x)) for x in v):
            errors.append(f"{where}: {key} must be a list of absolute paths (or ~/...)")
            v = []
        elif v and not read_only:
            errors.append(f"{where}: {key} is allowed only with read_only = true")
        git[key] = tuple(os.path.expanduser(x) for x in v)
        bad = [x for x in git[key] if not re.fullmatch(r"/[A-Za-z0-9_./-]*", x) or os.path.realpath(x) == "/"]
        if bad:
            errors.append(f"{where}: {key} {bad[0]!r}: use letters, digits and _./- only, and not /")
    scope = raw.get("review_scope", False)
    if not isinstance(scope, bool):
        errors.append(f"{where}: review_scope must be true or false")
        scope = False
    elif scope and not read_only:
        errors.append(f"{where}: review_scope is allowed only with read_only = true")
    from .agentguard import FETCH_URL
    urls = raw.get("fetch_urls", [])
    if not _str_list(urls) or not all(FETCH_URL.fullmatch(u) for u in urls):
        errors.append(f"{where}: fetch_urls must be a list of https URLs (letters, digits and ._~/-)")
        urls = []
    elif urls and not read_only:
        errors.append(f"{where}: fetch_urls is allowed only with read_only = true")
    gh_wrapper = raw.get("gh_wrapper", False)
    if not isinstance(gh_wrapper, bool):
        errors.append(f"{where}: gh_wrapper must be true or false")
        gh_wrapper = False
    elif gh_wrapper and not read_only:
        errors.append(f"{where}: gh_wrapper is allowed only with read_only = true")
    if bool(git["git_roots"]) != bool(git["git_repos"]):
        errors.append(f"{where}: git_roots and git_repos go together (git -C needs both)")
    tools = vals["tools"]
    if read_only:
        bad = [t for t in tools if t.split("(", 1)[0] not in READ_ONLY_TOOLS]
        if not tools:
            errors.append(f"{where}: a read_only agent must set tools, from {', '.join(READ_ONLY_TOOLS)} (without "
                          "tools it inherits every tool, some of which write)")
        elif bad:
            errors.append(f"{where}: tools {', '.join(bad)} not allowed in a read_only agent; it may list only "
                          f"{', '.join(READ_ONLY_TOOLS)}")
        if _lists_tool(tools, "Agent") and not spawn:
            errors.append(f"{where}: read_only agent lists Agent in tools without spawn_only; an unrestricted "
                          "Agent tool escapes read_only (set spawn_only to the agents it may run)")
    if spawn and not _lists_tool(tools, "Agent"):
        errors.append(f"{where}: spawn_only needs Agent in tools")
    if not ok or not isinstance(desc, str) or body is None:
        return None, name if ok else None
    return Agent(name, desc, prompt, vals.get("model"), vals.get("effort"), tools, vals["skills"],
                 mem, omit, body, read_only, tuple(spawn), tuple(dis), tuple(runs), git["git_roots"],
                 git["git_repos"], scope, tuple(urls), gh_wrapper), name


def _load_target(raw, known, names, dirs, errors):
    if not isinstance(raw, dict):
        errors.append("target: each [[target]] must be a table")
        return None
    name = raw.get("name")
    where = f"target {name!r}"
    for k in sorted(set(raw) - TARGET_KEYS):
        errors.append(f"{where}: unknown key {k}")
    good = True
    if not _is_name(name):
        errors.append(f"{where}: name must match {NAME_RE.pattern}")
        good = False
    elif name in names:
        errors.append(f"{where}: duplicate target name")
        good = False
    else:
        names.add(name)
    d = raw.get("dir")
    dpath = None
    if not (isinstance(d, str) and d):
        errors.append(f"{where}: dir must be a non-empty string")
        good = False
    else:
        try:
            dpath = Path(d).expanduser()
            key = dpath.resolve()
        except (RuntimeError, ValueError, OSError):
            errors.append(f"{where}: dir {d!r} is not a valid path")
            good = False
            key = None
        if key is None:
            pass
        elif not dpath.is_absolute():
            errors.append(f"{where}: dir {d!r} must be absolute or start with ~")
            good = False
        elif key in dirs:
            errors.append(f"{where}: dir {d!r} is already used by target {dirs[key]!r}")
            good = False
        else:
            dirs[key] = name
    agents = raw.get("agents")
    if not _str_list(agents) or not agents:
        errors.append(f"{where}: agents must be a non-empty list of agent names")
        good = False
    else:
        for a in agents:
            if a not in known:
                errors.append(f"{where}: unknown agent {a!r}")
                good = False
    direct = raw.get("direct", False)
    if not isinstance(direct, bool):
        errors.append(f"{where}: direct must be true or false")
        good = False
    user = raw.get("user", False)
    if not isinstance(user, bool):
        errors.append(f"{where}: user must be true or false")
        good = False
    elif user and direct is not True:
        errors.append(f"{where}: user = true needs direct = true (a profile's agents dir has no staging copy)")
        good = False
    return Target(name, dpath, tuple(agents), direct, user) if good else None


def load(p=None):
    """The catalog, None when the file is absent; CatalogError lists every problem found."""
    p = Path(p) if p else path()
    if not p.is_file():
        return None
    try:
        data = tomllib.loads(p.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, OSError, UnicodeDecodeError) as e:
        raise CatalogError([f"{p}: {e}"]) from e
    errors = []
    for k in sorted(set(data) - {"agent", "target", "gh_tokens"}):
        errors.append(f"{p.name}: unknown top-level key {k}")
    gh_tokens = _load_gh_tokens(data.get("gh_tokens", {}), p.name, errors)
    agents, seen, known = {}, set(), set()
    for raw in data.get("agent", []):
        agent, name = _load_agent(raw, seen, errors)
        if name:
            known.add(name)  # a name defined but invalid elsewhere is not also reported as "unknown"
        if agent:
            agents[name] = agent
    for a in agents.values():
        for n in a.spawn_only:
            if n not in known:
                errors.append(f"agent {a.name!r}: spawn_only names {n!r}, which is not an agent in the catalog")
            elif a.read_only and n in agents and not agents[n].read_only:
                errors.append(f"agent {a.name!r}: spawn_only names {n!r}, which is not read_only; a read_only "
                              "agent may spawn only read_only agents")
    from .agentgh import account_catalog
    for a in agents.values():
        if a.gh_wrapper and not gh_tokens:
            errors.append(f"agent {a.name!r}: gh_wrapper needs a [gh_tokens] table (owner = \"keychain:<service>\")")
        elif a.gh_wrapper and p.resolve() != account_catalog().resolve():
            errors.append(f"agent {a.name!r}: gh_wrapper needs this catalog at {account_catalog()}, where "
                          "`hk agents gh` reads it (not under HOME or XDG_CONFIG_HOME set elsewhere)")
    targets, names, dirs = [], set(), {}
    for raw in data.get("target", []):
        t = _load_target(raw, known, names, dirs, errors)
        if t:
            targets.append(t)
    if errors:
        raise CatalogError(errors)
    return Catalog(agents, targets, p, gh_tokens)


GH_OWNER = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
KEYCHAIN_REF = re.compile(r"keychain:([A-Za-z0-9][A-Za-z0-9_.-]*)")     # never `-w`-like: it is an argv word


def load_gh_tokens(p):
    """Only the `[gh_tokens]` table of the catalog file `p` ({} when the file or the table is absent), for
    `hk agents gh`: the agents and their prompt files play no part. CatalogError lists its problems."""
    try:
        data = tomllib.loads(Path(p).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (tomllib.TOMLDecodeError, OSError, UnicodeDecodeError) as e:
        raise CatalogError([f"{p}: {e}"]) from e
    errors = []
    out = _load_gh_tokens(data.get("gh_tokens", {}), Path(p).name, errors)
    if errors:
        raise CatalogError(errors)
    return out


def _load_gh_tokens(raw, where, errors):
    """`[gh_tokens]`: GitHub owner -> "keychain:<service>", the read-only token `hk agents gh` uses for that owner's
    repositories. Only a keychain item: the catalog never holds a token."""
    if not isinstance(raw, dict):
        errors.append(f"{where}: gh_tokens must be a table (owner = \"keychain:<service>\")")
        return {}
    out, seen = {}, {}
    for owner, ref in raw.items():
        if owner.lower() in seen:
            errors.append(f"{where}: gh_tokens: owners {seen[owner.lower()]!r} and {owner!r} differ only in case "
                          "(GitHub names are case-insensitive)")
            continue
        seen[owner.lower()] = owner
        if not GH_OWNER.fullmatch(owner):
            errors.append(f"{where}: gh_tokens: owner {owner!r} is not a GitHub user or organisation name")
        elif not isinstance(ref, str) or not KEYCHAIN_REF.fullmatch(ref):
            errors.append(f"{where}: gh_tokens.{owner} must be \"keychain:<service>\" (letters, digits and _.-, starting with a letter or digit)")
        else:
            out[owner] = ref
    return out


GENERATED = "# generated by hk agents generate from agents.toml \u2014 edit the catalog, not this file"


def _q(v):
    return json.dumps(v, ensure_ascii=False)


def guard_bin():
    """The herdr-kit launcher the generated guard hooks run: the stable `releases/current` path when this code
    runs from an installed release (it survives the next release) or when a release is installed at all (`hk` from
    a dev checkout renders the same hooks as production), else this checkout's `bin/herdr-kit`."""
    from .compact import releases_dir
    rel = releases_dir()
    current = rel / "current" / "bin" / "herdr-kit"
    try:
        inside = Path(ROOT).resolve().is_relative_to(rel.resolve())
    except (OSError, RuntimeError):
        inside = False
    if inside or (current.is_file() and os.access(current, os.X_OK)):
        return current
    return Path(ROOT) / "bin" / "herdr-kit"


def _disallowed(agent):
    out = list(WRITE_TOOLS) if agent.read_only else []
    if agent.read_only and not agent.tools:
        out.append("Agent")     # no `tools` inherits every tool, Agent too: unrestricted, it escapes read_only
    return out + [t for t in agent.disallowed_tools if t not in out]


def guard_argvs(agent):
    """[(matcher, argv)] of the guards `agent`'s definition runs: the one source for the rendered hook commands and
    for doctor's known-bad check (which runs the argv itself, never text read back from a file)."""
    hk = [str(guard_bin()), "agents", "guard"]
    out = []
    if agent.read_only:
        out.append(("Bash", hk + ["--read-only"] + [w for c in agent.run_commands for w in ("--run-command", c)]
                    + [w for r in agent.git_roots for w in ("--git-root", r)]
                    + [w for r in agent.git_repos for w in ("--git-repo", r)]
                    + (["--review-scope", str(guard_bin())] if agent.review_scope else [])
                    + [w for u in agent.fetch_urls for w in ("--fetch-url", u)]
                    + (["--gh-wrapper", str(guard_bin())] if agent.gh_wrapper else [])
                    + (["--run-wrapper", str(guard_bin())] if _run_wrapper(agent) else [])))
    if agent.spawn_only:
        out.append(("Agent|Task", hk + ["--spawn-only", ",".join(agent.spawn_only)]))
    return out


def _run_wrapper(agent):
    """`hk agents run <dir>`: an agent with project commands and trusted directories runs the commands there (it
    starts in its caller's directory, and `cd` is refused)."""
    return _wants_run_wrapper(agent) and _guard_takes_run_wrapper()


def _wants_run_wrapper(agent):
    return bool(agent.run_commands and agent.git_roots and agent.git_repos)


def _guard_takes_run_wrapper():
    """Whether the guard accepts this release's path for `--run-wrapper` (else it would refuse every Bash call)."""
    from . import agentguard
    return agentguard.GIT_C_PATH.fullmatch(str(guard_bin())) is not None


def hook_command(argv):
    """The shell command of a guard hook. `|| exit 2`: a launcher that cannot run (no Python 3.11, a missing
    release) exits 1 or 127, which Claude Code would not treat as a block; any non-zero exit becomes 2, and a real
    allow stays 0."""
    return " ".join(shlex.quote(w) for w in argv) + " || exit 2"


def _guard_hooks(agent):
    """PreToolUse hooks that run `hk agents guard` (exit 2 refuses)."""
    pre = [{"matcher": m, "hooks": [{"type": "command", "command": hook_command(argv)}]}
           for m, argv in guard_argvs(agent)]
    return {"PreToolUse": pre} if pre else None


def _tooling_note(agent):
    """What the catalog lets this agent run beyond the defaults, so it uses it instead of guessing."""
    lines = []
    if agent.fetch_urls:
        lines.append("- `curl` may GET only these URLs (options -q first, -s -S -f -I -i and -m): "
                     + ", ".join(f"`{u}`" for u in agent.fetch_urls) + ".")
    if agent.gh_wrapper:
        lines.append(f"- `gh`: run it as `{guard_bin()} agents gh <gh arguments>`, with `-R OWNER/REPO` or a "
                     "https://github.com/ URL; it uses the read-only token for that owner. Plain `gh` is refused (it can "
                     "ask the operator for a biometric unlock, or hold an expired session token).")
    if _run_wrapper(agent):
        lines.append(f"- Project commands (lint, tests): run them in the project as `{guard_bin()} agents run "
                     "<project path> <command> [paths or test selectors]`, with the path of a repository or a linked "
                     "work tree the catalog allows (as for `git -C`); a path after the command is relative to the "
                     "project.")
    return "\n\n## Tooling here\n\n" + "\n".join(lines) if lines else ""


def render(agent):
    """The definition file text: frontmatter in a fixed key order, then the prompt body."""
    lines = ["---", GENERATED, f"name: {_q(agent.name)}", f"description: {_q(agent.description)}"]
    if agent.tools:
        lines.append(f"tools: {_q(', '.join(agent.tools))}")
    dis = _disallowed(agent)
    if dis:
        lines.append(f"disallowedTools: {_q(', '.join(dis))}")
    if agent.model:
        lines.append(f"model: {_q(agent.model)}")
    if agent.effort:
        lines.append(f"effort: {_q(agent.effort)}")
    if agent.skills:
        lines.append("skills: [" + ", ".join(_q(s) for s in agent.skills) + "]")
    if agent.memory:
        lines.append(f"memory: {_q(agent.memory)}")
    if agent.omit_claude_md:
        lines.append("omitClaudeMd: true")
    hooks = _guard_hooks(agent)
    if hooks:
        lines.append(f"hooks: {_q(hooks)}")       # JSON flow style is valid YAML
    lines += ["---", ""]
    body = agent.body.replace("{{herdr_kit_bin}}", str(guard_bin())).rstrip("\n") + _tooling_note(agent)
    return "\n".join(lines) + "\n" + body.rstrip("\n") + "\n"


def staging_dir(target):
    return config.state_dir() / "agents" / target.name / ".claude" / "agents"


def agents_dir(target):
    """Where Claude Code reads the target's definitions: <profile>/agents for a user target, else
    <project>/.claude/agents."""
    return target.dir / "agents" if target.user else target.dir / ".claude" / "agents"


def dest_dir(target):
    return agents_dir(target) if target.direct else staging_dir(target)


def in_git_worktree(d):
    """Whether `d`, or its nearest existing ancestor if `d` is missing, is inside a git work tree, inside a git dir
    (`.git` itself) or in a bare repository.

    True or False; None when git cannot answer (git missing, or `rev-parse` failed for any reason other than
    "not a git repository"). The caller must treat None as unknown and refuse. git runs without any `GIT_*`
    variable of the caller (a `GIT_DIR` would answer for another repository)."""
    d = Path(d)
    while not d.is_dir() and d != d.parent:
        d = d.parent
    try:
        # C locale: the "not a git repository" text below is git's untranslated message
        env = {k: v for k, v in os.environ.items() if k != "LANGUAGE" and not k.startswith("GIT_")} | {"LC_ALL": "C"}
        r = subprocess.run(["git", "-C", str(d), "rev-parse", "--is-inside-work-tree", "--is-inside-git-dir",
                            "--is-bare-repository"], capture_output=True, text=True, env=env)
    except OSError:
        return None
    if r.returncode == 0:
        answers = r.stdout.split()
        if len(answers) != 3 or not set(answers) <= {"true", "false"}:
            return None
        return "true" in answers
    return False if "not a git repository" in r.stderr else None


def _real(p):
    """`p` with every existing symlink followed; None when it cannot be resolved (a loop)."""
    try:
        return Path(p).resolve()
    except (OSError, RuntimeError):
        return None


NEW_FILE = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)


def _create(path, data):
    """Create `path` and write `data`; never through a symlink or over an existing name (FileExistsError)."""
    fd = os.open(path, NEW_FILE, 0o644)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
    except BaseException:
        os.unlink(path)
        raise


def _atomic_write(f, text):
    """Write `text` to `f` through a new temp file in the same directory, then os.replace, so a reader never sees a
    half-written definition. A name that already exists (a symlink planted there too) is skipped, not followed."""
    data = text.encode("utf-8")
    for n in range(100):
        tmp = f.with_name(f".{f.name}.tmp-{os.getpid()}" + (f"-{n}" if n else ""))
        try:
            _create(tmp, data)
        except FileExistsError:
            continue
        try:
            os.replace(tmp, f)
        finally:
            tmp.unlink(missing_ok=True)
        return
    raise OSError(f"no free temp name next to {f}")


def _backup(f, stamp):
    """Copy `f` to `<f>.bak-<stamp>`, or `-1`, `-2`, ... when that name is taken (by anything, a dangling symlink
    too): a backup is never overwritten and never written through a link."""
    data = f.read_bytes()
    n = 0
    while True:
        dst = f.with_name(f"{f.name}.bak-{stamp}" + (f"-{n}" if n else ""))
        n += 1
        if os.path.lexists(dst):
            continue
        try:
            _create(dst, data)
        except FileExistsError:
            continue
        shutil.copystat(f, dst)
        return dst


def _read(f):
    """The file's text, or None when it is absent or cannot be read as UTF-8."""
    try:
        return f.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _generated(text):
    return text is not None and text.startswith(f"---\n{GENERATED}\n")


def write(catalog, now=None, force=False):
    """Write every target's definitions; all targets are validated first. Rows: (target, file, new|changed|same).

    In a direct target a file that hk agents did not generate (hand-written, or unreadable) is replaced only with
    `force`, after its backup."""
    errors = []
    for t in catalog.targets:
        if not t.direct:
            continue
        real_dir, real_dest = _real(t.dir), _real(dest_dir(t))
        if real_dir is None or real_dest is None:
            errors.append(f"target {t.name!r}: cannot resolve direct target dir {str(t.dir)!r} (symlink loop?); "
                          "refusing the direct write")
            continue
        if not real_dir.is_dir():
            errors.append(f"target {t.name!r}: direct target dir {str(t.dir)!r} does not exist; "
                          "create it first or drop direct")
            continue
        # The real place the files land (`.claude` may be a symlink into a checkout), and the dir itself.
        answers = [in_git_worktree(p) for p in dict.fromkeys((real_dest, real_dir))]
        where = str(t.dir) if real_dest == real_dir / agents_dir(t).relative_to(t.dir) else f"{t.dir} (writes to {real_dest})"
        if True in answers:
            errors.append(f"target {t.name!r}: direct target dir {where!r} is inside a git work tree, git dir or "
                          "bare repository; herdr does not write into project checkouts")
        elif None in answers:
            errors.append(f"target {t.name!r}: cannot tell whether direct target dir {where!r} is inside "
                          "a git work tree (git missing or failed); refusing the direct write")
        elif not force:
            for name in dict.fromkeys(t.agents):
                f = dest_dir(t) / f"{name}.md"
                if os.path.lexists(f) and not _generated(_read(f)):
                    errors.append(f"target {t.name!r}: {f} was not generated by hk agents (hand-written?); "
                                  "hk agents generate --force backs it up and replaces it")
    if errors:
        raise CatalogError(errors)
    stamp = (now or datetime.now()).strftime("%Y%m%dT%H%M%S")
    rows = []
    for t in catalog.targets:
        d = dest_dir(t)
        for name in t.agents:
            f, text = d / f"{name}.md", render(catalog.agents[name])
            if not f.exists():
                status = "new"
            elif _read(f) == text:
                status = "same"
            else:
                status = "changed"
            if status != "same":
                d.mkdir(parents=True, exist_ok=True)
                if status == "changed" and t.direct:
                    _backup(f, stamp)
                _atomic_write(f, text)
            rows.append((t, f, status))
    return rows


def drift(catalog):
    """One row (target, agent, state) per unique target/agent: the project file against the rendered text.

    `in sync` first; else a non-direct target whose staging file is absent or stale is `not generated`;
    else `missing in project` or `differs`."""
    rows = []
    for t in catalog.targets:
        for name in dict.fromkeys(t.agents):
            text = render(catalog.agents[name])
            proj = agents_dir(t) / f"{name}.md"
            present = proj.is_file()
            have = _read(proj) if present else None
            if have == text:
                state = "in sync"
            elif not t.direct and not _same(staging_dir(t) / f"{name}.md", text):
                state = "not generated"
            else:
                state = "differs" if present else "missing in project"
            rows.append((t.name, name, state))
    return rows


def _same(f, text):
    return _read(f) == text


def _split_drift(catalog, rows):
    """(direct rows not in sync, staging rows not in sync). Only the first are an error: a staging target's files
    are copied into the project by hand, so its drift is information."""
    direct = {t.name for t in catalog.targets if t.direct}
    off = [r for r in rows if r[2] != "in sync"]
    return [r for r in off if r[0] in direct], [r for r in off if r[0] not in direct]


def _load_or_report():
    """(catalog, rc): rc is None when there is a usable catalog, else the exit code already reported."""
    try:
        cat = load()
    except CatalogError as e:
        for line in e.errors:
            print(line, file=sys.stderr)
        return None, 1
    if cat is None:
        print(f"no agent catalog ({path()})")
        return None, 0
    return cat, None


def cmd_generate(force=False):
    cat, rc = _load_or_report()
    if rc is not None:
        return rc
    try:
        rows = write(cat, force=force)
    except CatalogError as e:
        for line in e.errors:
            print(line, file=sys.stderr)
        return 1
    for t, f, status in rows:
        print(f"{t.name}  {f.stem}  {status}  {f}")
    if not _guard_takes_run_wrapper():
        for a in cat.agents.values():
            if _wants_run_wrapper(a):
                print(f"agent {a.name!r}: no `agents run`: the guard does not accept the release path {guard_bin()} "
                      "(only letters, digits and _./-), so its project commands cannot run in the project",
                      file=sys.stderr)
    return 0


def cmd_status(as_json=False):
    cat, rc = _load_or_report()
    if rc is not None:
        return rc
    rows = drift(cat)
    if as_json:
        print(json.dumps([{"target": t, "agent": a, "state": s} for t, a, s in rows], ensure_ascii=False, indent=2))
    else:
        for t, a, s in rows:
            print(f"{t}  {a}  {s}")
    return 1 if _split_drift(cat, rows)[0] else 0


def guard_problems(catalog):
    """[(file, guard path)] for every generated or project definition whose hook runs a guard that does not exist
    or is not executable: Claude Code does not block on a hook that cannot run, so that guard fails open."""
    out, seen = [], set()
    for t in catalog.targets:
        for name in dict.fromkeys(t.agents):
            for f in (dest_dir(t) / f"{name}.md", agents_dir(t) / f"{name}.md"):
                if f in seen:
                    continue
                seen.add(f)
                text = _read(f) if f.is_file() else None
                for cmd in _hook_commands(text or ""):
                    try:
                        exe = shlex.split(cmd)[0]
                    except (ValueError, IndexError):
                        exe = cmd
                    if not (os.path.isfile(exe) and os.access(exe, os.X_OK)):
                        out.append((f, exe))
    return out


# Known-bad calls by matcher. The Agent one names a type no catalog agent can have (a built-in name is refused).
KNOWN_BAD = {"Bash": {"tool_name": "Bash", "tool_input": {"command": "git push"}},
             "Agent|Task": {"tool_name": "Agent", "tool_input": {"subagent_type": "general-purpose"}}}
DIFFERS = "differs"


def lax_guards(catalog):
    """[(file, what, detail)] for every generated or project definition whose frontmatter is not byte for byte what
    the catalog renders (`differs`: the file's text is never run), or whose catalog guard, run as an argv without a
    shell, does not refuse a known-bad call with exit 2 (`exit`: the code). Each distinct argv runs once."""
    out, ran = [], {}
    for t in catalog.targets:
        for name in dict.fromkeys(t.agents):
            agent = catalog.agents[name]
            want = guard_argvs(agent)
            expected = sorted((m, hook_command(argv)) for m, argv in want)
            for f in dict.fromkeys((dest_dir(t) / f"{name}.md", agents_dir(t) / f"{name}.md")):
                text = _read(f) if f.is_file() else None
                if text is None:
                    continue
                exact = not want or _frontmatter_text(text) == _frontmatter_text(render(agent))
                if not exact or sorted(_hook_entries(text)) != expected:
                    out.append((f, DIFFERS, None))
                    continue
                for matcher, argv in want:
                    key = tuple(argv)
                    if key not in ran:
                        ran[key] = _run_guard(argv, KNOWN_BAD[matcher])
                    if ran[key] != 2:
                        out.append((f, "exit", ran[key]))
    return out


def _frontmatter_text(text):
    """The frontmatter of a definition as text, byte for byte. A guarded definition must carry exactly what generate
    writes there: the same command with `async`, a `timeout`, another `type`, an `if` filter, a second spelling of
    the `hooks` key (an escape, `? hooks`, a tag, an anchor) or a repeated `PreToolUse` may not block, and which key
    a YAML parser keeps is not ours to guess. The body below it is the project's to edit."""
    if not text.startswith("---\n"):
        return None
    end = text.find("\n---\n", 3)
    return text[:end] if end >= 0 else None


def _run_guard(argv, payload):
    try:
        return subprocess.run(list(argv), input=json.dumps(payload), capture_output=True, text=True,
                              timeout=30).returncode
    except (OSError, subprocess.TimeoutExpired):
        return None


HOOKS_KEY = re.compile(r"""["']?hooks["']?[ \t]*:""")


def _hooks_lines(text):
    """The `hooks:` lines of a definition's frontmatter (a generated one has at most one). A hooks key in any other
    form (a YAML block, `hooks:{}`, a quoted key) is never what generate writes: it comes back as unreadable, so it
    differs from every rendering."""
    if not text.startswith("---\n"):
        return []
    out = []
    for line in text.split("\n")[1:]:
        if line == "---":
            break
        if line.startswith("hooks: "):
            out.append(line[len("hooks: "):])
        elif HOOKS_KEY.match(line):
            out.append("<hooks key in another form>")
    return out


def _parse_hooks(line):
    """(matcher, command) of a hooks line. generate writes PreToolUse hooks only, at least one: another event, or a
    hooks line with no hook, comes back as unreadable, so it differs from every rendering."""
    try:
        hooks = json.loads(line)
        if set(hooks) != {"PreToolUse"}:
            raise KeyError("event")
        out = [(m["matcher"], h["command"]) for m in hooks["PreToolUse"] for h in m["hooks"]]
        if not out:
            raise KeyError("empty")
        return out
    except (ValueError, KeyError, TypeError):
        return [("Bash", "<unreadable hooks line>")]


def _hook_entries(text):
    """(matcher, command) of the `hooks:` frontmatter line of a generated definition. More than one `hooks:` line
    is never what generate writes, and which one Claude Code reads is not ours to guess: it is reported as such,
    so it differs from every rendering."""
    lines = _hooks_lines(text)
    if len(lines) > 1:
        return [("Bash", "<more than one hooks line>")]
    return _parse_hooks(lines[0]) if lines else []


def _hook_commands(text):
    """The commands of every `hooks:` frontmatter line of a definition (each one's executable must exist)."""
    return [cmd for line in _hooks_lines(text) for _, cmd in _parse_hooks(line)]


def doctor_check(check):
    """Add one warn line when the catalog is broken or a direct target's definitions differ from the project, one
    info line when a staging target's do, one fail line when a definition's guard hook cannot run, and one ok line
    when none of these; never raises."""
    from .doctor import FAIL, OK, OPTIONAL, WARN
    try:
        cat = load()
        if cat is None:
            return
        bad = guard_problems(cat)
        lax = []
        if bad:
            f, exe = bad[0]
            more = f" (and {len(bad) - 1} more)" if len(bad) > 1 else ""
            check(FAIL, f"agent catalog: {f} runs guard {exe}, which is missing or not executable, so its "
                        f"read_only/spawn_only hook would fail open{more}",
                  "install herdr-kit there, or hk agents generate and copy the files again", id="agent_catalog")
        else:
            lax = lax_guards(cat)
            if lax:
                f, what, rc = lax[0]
                more = f" (and {len(lax) - 1} more)" if len(lax) > 1 else ""
                if what == DIFFERS:
                    check(FAIL, f"agent catalog: the guard hook command of {f} differs from the catalog, so it was "
                                f"not run; regenerate with `hk agents generate`{more}",
                          "hk agents generate (and copy the staged files into the project again)", id="agent_catalog")
                else:
                    check(FAIL, f"agent catalog: the guard of {f} did not refuse a known-bad call (git push / a "
                                f"general-purpose spawn): exit {rc}, not 2{more}",
                          "hk agents generate, then check the guard command in the file", id="agent_catalog")
        rows = drift(cat)
        direct, staged = _split_drift(cat, rows)
        if not (bad or lax or direct or staged):
            guarded = any(guard_argvs(cat.agents[n]) for t in cat.targets for n in t.agents)
            check(OK, f"agent catalog: {len(rows)} definition(s) in sync"
                      + ("; their guards refuse a known-bad call" if guarded else ""), id="agent_catalog")
        if direct:
            check(WARN, f"agent catalog: {len(direct)} definition(s) differ from the projects", "hk agents status",
                  id="agent_catalog")
        if staged:
            check(OPTIONAL, f"agent catalog: {len(staged)} staged definition(s) not copied into the projects",
                  "hk agents status", id="agent_catalog")
    except CatalogError as e:
        check(WARN, f"agent catalog: {e.errors[0]}", "hk agents status", id="agent_catalog")
    except Exception as e:  # noqa: BLE001 - a doctor check must never break doctor
        check(WARN, f"agent catalog: {e}", "hk agents status", id="agent_catalog")
