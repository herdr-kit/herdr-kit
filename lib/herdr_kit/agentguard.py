# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk agents guard`: the PreToolUse hook that catalog agents with `read_only` or `spawn_only` carry in their
frontmatter.

It reads one hook event (JSON) on stdin. Exit 0 allows the tool call; exit 2 refuses it, and the one stderr line
goes back to the model. Anything it cannot read is refused (fail closed).

- `--read-only` (matcher Bash) is an ALLOWLIST. A command passes only when:
  1. outside quotes it has none of the characters a shell expands or chains with (backslash, backtick, `$`,
     braces, `;`, `&`, `<`, `>`, newline, `!`, `#`, `*`, `?`, `[`), except the tokens `2>&1`, `>/dev/null` and
     `2>/dev/null`. Inside single quotes everything but `$`, backtick and newline is a literal (a pattern for
     grep/find/jq); inside double quotes `*?[{}#;&<>` are, and a backslash before any character but `$`, backtick,
     `"`, backslash and newline (so the guard and the shell agree where the quote ends); `!` stays refused there;
  2. it is one pipeline `read | filter | filter ...` (no `&&`, `||`, subshells or assignments);
  3. the first command is an allowed read command and every later one an allowed filter, each with options from
     its own exact list (no abbreviations), and the command word a bare name.
- `--run-command <prefix>` (repeatable, with `--read-only`): a pipeline whose first command starts word for word
  with a prefix (the project's own lint/test command) also passes when every word after the prefix is a path or a
  test selector (no `-` at the start, no `=`; a bare `--` passes; for `make` no word at all); flags belong in the
  prefix. `pnpm --filter <package>`, `-F`, `-C <dir>` and `--dir <dir>` before the rest are read as plain `pnpm`
  when the value is a package name or a relative path inside the work tree. That runs
  project code the guard cannot see: trust in the project's tests, not a sandbox.
- `--git-root <dir>` and `--git-repo <dir>` (repeatable, both needed, with `--read-only`): `git -C <d> ...` passes
  when `<d>`, with no symlink on the way, is one of the repositories (its `.git` a directory) or is under a root and
  a linked work tree of one of them (`<d>/.git` is a plain file `gitdir: <repo>/.git/worktrees/<name>`).
- `--run-wrapper <herdr-kit>` (with `--run-command`, `--git-root` and `--git-repo`): `<herdr-kit> agents run <d>
  <project command>` passes when `<d>` passes the `git -C` check below and the rest passes `--run-command`; the
  wrapper runs the command in `<d>`. A subagent starts in its caller's directory, not in the project under review.
- `command gh|git ...` takes the checks of `gh|git` (`gh` can be a shell function); any other `command` is
  refused. A subagent runs in its session's directory and `cd` is refused;
  any other `-C` would let git read the config of a repository planted on disk (core.fsmonitor runs code).
- `--fetch-url <url>` (repeatable, with `--read-only`): `curl` makes one request (GET, or HEAD with `-I`) to exactly
  one of these https URLs, with only the options `-s -S -f -I -i`, a time limit and `-q` as the first argument (it
  turns off ~/.curlrc); no output file, method, header, data, config file or redirect.
- A repository whose `core.hooksPath` is outside its .git still allows the `git -C` subcommands that never touch
  the index (`log`, `show`, `rev-parse` ...): only commands that refresh the index run the hooks.
- `--spawn-only a,b` (matcher Agent|Task): allows only those `subagent_type` values, and only the tool_input keys
  subagent_type, prompt, description, model, effort and run_in_background (no `isolation`, `name` or
  `team_name`); a missing type (general-purpose) is refused.

Kept small and free of herdr-kit's other modules: it runs before every Bash call of a read-only agent."""
import json
import os
import re
import shlex
import sys

PREFIX = "hk agents guard: "
WAY_OUT = ("only allowlisted read commands run here; report the command to the caller as \"not run (guard)\" "
           "instead of working around it")
MAX_BYTES, MAX_WORDS = 4096, 256

FORBIDDEN = set("\\`${};&<>!#*?[\n\r")
# Inside quotes the shell (bash, zsh) expands less. `$` and the backtick stay refused even in single quotes: a jq
# program reads `$ENV` itself. In double quotes `\` escapes these five, and `"a\"` read as closed would make the guard
# see as quoted what the shell runs as code; before any other character it is a literal backslash, in shlex too.
NEVER_QUOTED = set("`$\n\r")
NEVER_DOUBLE = NEVER_QUOTED | {"!"}
DOUBLE_ESCAPED = set("`$\"\\\n")
REDIRECT = re.compile(r"(?<!\S)(?:2>&1|2?>[ \t]*/dev/null)(?!\S)")
BARE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
ANY = None


def _digits(v):
    return v.lstrip("+-").isdigit()


class Spec:
    """The options and positional arguments one command may take. `values` maps an option that takes a value
    (next word, or `--opt=value`) to a check of the value (None: any); an option in `attached` takes it only as
    `--opt=value`, for a command that may not read the next word as its value."""

    def __init__(self, flags=(), values=None, patterns=(), cluster="", min_pos=0, max_pos=None, filter_pos=None,
                 attached=()):
        self.flags = frozenset(flags)
        self.values = dict(values or {})
        self.attached = frozenset(attached)
        self.patterns = tuple(re.compile(p) for p in patterns)
        self.cluster = re.compile(f"-[{re.escape(cluster)}]+") if cluster else None
        self.min_pos, self.max_pos = min_pos, max_pos
        self.filter_pos = max_pos if filter_pos is None else filter_pos


class Refuse(Exception):
    pass


def check_args(name, spec, args, as_filter=False, dash_positional=True, double_dash=False, positional=None):
    """`--` ends the options only where `double_dash` (git, which takes paths after it); every other command is
    refused it, because some (find) still evaluate what follows. `positional`, when given, checks each positional
    argument."""
    pos, i, after_dd = 0, 0, False
    while i < len(args):
        a = args[i]
        i += 1
        if after_dd or not a.startswith("-") or (a == "-" and dash_positional):
            if positional is not None and not positional(a):
                raise Refuse(f"argument `{a}` of `{name}` is not allowed")
            pos += 1
            continue
        if a == "--":
            if not double_dash:
                raise Refuse(f"`--` is not allowed with `{name}`")
            after_dd = True
            continue
        if a in spec.flags:
            continue
        if a in spec.attached:
            raise Refuse(f"`{name} {a}` takes its value attached: `{a}=<value>`")
        if a in spec.values:
            if i >= len(args):
                raise Refuse(f"`{name} {a}` needs a value")
            check = spec.values[a]
            if check is not ANY and not check(args[i]):
                raise Refuse(f"`{name} {a} {args[i]}` is not allowed")
            i += 1
            continue
        opt, eq, val = a.partition("=")
        if eq and opt.startswith("--") and opt in spec.values:
            check = spec.values[opt]
            if check is not ANY and not check(val):
                raise Refuse(f"`{name} {a}` is not allowed")
            continue
        if any(p.fullmatch(a) for p in spec.patterns) or (spec.cluster and spec.cluster.fullmatch(a)):
            continue
        raise Refuse(f"option `{a}` of `{name}` is not on the allowlist")
    limit = spec.filter_pos if as_filter else spec.max_pos
    if pos < spec.min_pos or (limit is not None and pos > limit):
        raise Refuse(f"`{name}` with {pos} argument(s) is not allowed")


# --- git and gh ------------------------------------------------------------------------------------------------

GIT_SUBS = {"grep", "status", "diff", "log", "show", "rev-parse", "merge-base", "ls-files", "blame", "shortlog", "describe",
            "cat-file", "ls-tree", "diff-tree", "name-rev", "rev-list"}
GIT_LINE_RANGE = {"log", "show", "blame"}     # -L <range> means a line range only here
GIT_NEVER = {"--output", "-O", "--open-files-in-pager", "--upload-pack", "--ext-diff", "--textconv", "--exec",
             "--attr-source", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}
GIT = Spec(
    flags={"--stat", "--numstat", "--shortstat", "--name-only", "--name-status", "--oneline", "-p", "--patch",
           "--no-patch", "--no-color", "--color=never", "--cached", "--staged", "--merges", "--no-merges",
           "--first-parent", "--reverse", "--graph", "--decorate", "--abbrev-commit", "-s", "--short", "--porcelain",
           "-b", "--branch", "--is-inside-work-tree", "--show-toplevel", "--abbrev-ref", "--verify", "-q", "--quiet",
           "-w", "--ignore-all-space", "-M", "-C", "-t", "-e", "-r", "--summary", "--all", "--tags", "--pretty"},
    values={"--format": ANY, "--pretty": ANY, "-n": _digits, "--max-count": _digits, "--since": ANY,
            "--until": ANY, "--author": ANY, "--diff-filter": ANY, "-L": ANY, "--unified": _digits},
    patterns=(r"-\d+", r"-U\d+", r"-n\d+"),
    # git's long options take a value differently per subcommand (`--pretty` alone is a flag, `--format` and
    # rev-parse's `--since` read only `=`): accepting the value only attached means the next word is never one git
    # reads as an option of its own.
    attached={"--format", "--pretty", "--max-count", "--since", "--until", "--author", "--diff-filter", "--unified"})

# git grep reads its own short options (`-n` is a line number here, `-c` a count): a list of its own, without the
# pager (`-O`), pattern files, submodules or files outside the repository (`--no-index`). It reads the index, so it
# keeps the hooks check of the subcommands that may refresh it.
GIT_GREP = Spec(
    flags={"--line-number", "--ignore-case", "--word-regexp", "--invert-match", "--extended-regexp",
           "--fixed-strings", "--files-with-matches", "--count", "--cached", "--no-color",
           "--color=never", "--full-name", "--heading", "--break", "-q", "--quiet"},
    cluster="nilwvEFhHI",
    values={"-e": ANY, "-A": _digits, "-B": _digits, "-C": _digits, "-m": _digits, "--max-count": _digits,
            "--max-depth": _digits},
    patterns=(r"-[ABCm]\d+",),
    attached={"--max-count", "--max-depth"})

# gh talks only to github.com: a repository is OWNER/REPO (no HOST/ form) and a URL only https://github.com/...
# Any other host would get a TLS connection, and its name, path and SNI carry data out.
GH_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
GH_WORD = re.compile(r"[A-Za-z0-9_./-]+")
GH_URL = "https://github.com/"


def _gh_repo(v):
    return GH_REPO.fullmatch(v) is not None


def _gh_positional(sub):
    """The check of a positional gh argument: a number, a branch-like word (no `:`, no leading `-` or `/`, no dot in
    a first segment that could be a host) or a github.com URL; `gh repo view` takes OWNER/REPO or the URL."""
    def check(v):
        if v.startswith(GH_URL):
            return GH_WORD.fullmatch(v[len(GH_URL):]) is not None
        if sub == ["repo", "view"]:
            return _gh_repo(v)
        if v.isdigit():
            return True
        return (GH_WORD.fullmatch(v) is not None and not v.startswith(("-", "/"))
                and not ("/" in v and "." in v.split("/", 1)[0]))
    return check


GH_SUBS = {"pr": {"view", "diff", "checks", "list"}, "run": {"view", "list"}, "issue": {"view", "list"},
           "repo": {"view"}}
GH = Spec(flags={"--log", "--log-failed", "--name-only", "--patch", "--comments"},
          values={"--json": ANY, "-q": ANY, "--jq": ANY, "--color": lambda v: v == "never", "-R": _gh_repo,
                  "--repo": _gh_repo, "-L": _digits, "--limit": _digits, "--state": ANY, "--author": ANY,
                  "--branch": ANY, "--workflow": ANY})


def _git(args, as_filter):
    # No global option before the subcommand: `-C <dir>` would read the config of another repository (one embedded
    # in the reviewed change, with its own core.fsmonitor or diff.external), which runs code.
    if not args or args[0] not in GIT_SUBS:
        sub = args[0] if args else ""
        raise Refuse(f"`git {sub}` is not on the allowlist (" + ", ".join(sorted(GIT_SUBS)) + ")")
    if args[0] == "grep":
        for a in args[1:]:
            if a.partition("=")[0] in GIT_NEVER:
                raise Refuse(f"`git grep {a}` is never allowed")
        check_args("git grep", GIT_GREP, args[1:], dash_positional=False, double_dash=True)
        return
    for a in args[1:]:
        if a.partition("=")[0] in GIT_NEVER:
            raise Refuse(f"`git {args[0]} {a}` is never allowed")
        if a == "-L" and args[0] not in GIT_LINE_RANGE:
            raise Refuse(f"`git {args[0]} -L` is not allowed (only {', '.join(sorted(GIT_LINE_RANGE))} take a range)")
    check_args(f"git {args[0]}", GIT, args[1:], dash_positional=False, double_dash=True)


def _gh(args, as_filter):
    if len(args) < 2 or args[1] not in GH_SUBS.get(args[0], ()):
        raise Refuse(f"`gh {' '.join(args[:2])}` is not on the allowlist (pr view/diff/checks/list, run view/list, "
                     "issue view/list, repo view)")
    check_args(f"gh {args[0]} {args[1]}", GH, args[2:], dash_positional=False, positional=_gh_positional(args[:2]))


# --- plain readers and filters ---------------------------------------------------------------------------------

GREP_LONG = {"--line-number", "--recursive", "--ignore-case", "--fixed-strings", "--extended-regexp", "--count",
             "--files-with-matches", "--files-without-match", "--invert-match", "--word-regexp", "--no-messages",
             "--only-matching", "--with-filename", "--no-filename", "--quiet", "--color=never"}
READERS = {
    "ls": Spec(flags={"-l", "-a", "-A", "-h", "-R", "-1", "-t", "-r", "-d", "-la", "-lh"}),
    "cat": Spec(flags={"-n"}),
    "head": Spec(flags={"-q"}, values={"-n": _digits, "-c": _digits, "--lines": _digits},
                 patterns=(r"-\d+", r"-n\d+")),
    "tail": Spec(flags={"-q"}, values={"-n": _digits, "-c": _digits, "--lines": _digits},
                 patterns=(r"-\d+", r"-n\+?\d+")),
    "wc": Spec(cluster="lwcm"),
    "grep": Spec(flags=GREP_LONG, cluster="rnilvwcHhoEFsqxRIP",
                 values={"-e": ANY, "-A": _digits, "-B": _digits, "-C": _digits, "-m": _digits, "--include": ANY,
                         "--exclude": ANY, "--exclude-dir": ANY, "--max-count": _digits},
                 patterns=(r"-[ABCm]\d+",)),
    "rg": Spec(flags={"--hidden", "--no-ignore", "--files", "--no-heading", "--line-number", "--json",
                      "--fixed-strings", "--ignore-case", "--smart-case", "--count", "--files-with-matches",
                      "--word-regexp", "--invert-match", "--color=never"}, cluster="nilcwvFSu",
               values={"-t": ANY, "--type": ANY, "-T": ANY, "--type-not": ANY, "-g": ANY, "--glob": ANY,
                       "-A": _digits, "-B": _digits, "-C": _digits, "-m": _digits, "--max-count": _digits, "-e": ANY},
               patterns=(r"-[ABCm]\d+",)),
    "find": Spec(flags={"-print", "-print0", "-o", "-a", "-not", "-prune", "-empty"},
                 values={o: ANY for o in ("-name", "-iname", "-type", "-path", "-maxdepth", "-mindepth", "-newer",
                                          "-size", "-mtime")}),
    "stat": Spec(),
    "file": Spec(),
    "pwd": Spec(max_pos=0),
    "diff": Spec(flags={"-u", "-r", "-q", "--brief", "-N"}, patterns=(r"-U\d+",), min_pos=2, max_pos=2),
    "tree": Spec(flags={"-a", "-d", "--noreport"}, values={"-L": _digits, "-I": ANY}),
    "du": Spec(cluster="shac", values={"-d": _digits}, patterns=(r"-d\d+",)),
    "jq": Spec(flags={"--raw-output", "--compact-output", "--sort-keys", "--slurp"}, cluster="rcSsen", min_pos=0),
    "sort": Spec(cluster="rnuhfVb", values={"-k": ANY, "-t": ANY}, patterns=(r"-k.+", r"-t.")),
    "uniq": Spec(cluster="cdui", max_pos=1, filter_pos=0),
    "cut": Spec(flags={"-s", "--complement"}, values={"-d": ANY, "-f": ANY, "-c": ANY, "-b": ANY},
                patterns=(r"-[dfcb].+",)),
    "tr": Spec(cluster="dsc", min_pos=1, max_pos=2),
    "shasum": Spec(flags={"-b"}, values={"-a": lambda v: v in {"1", "224", "256", "384", "512"}}),
    "sha256sum": Spec(flags={"-b"}),
}
FILTERS = {"head", "tail", "grep", "rg", "wc", "sort", "uniq", "cut", "tr", "jq", "cat", "shasum", "sha256sum"}


def _plain(name):
    def check(args, as_filter):
        check_args(name, READERS[name], args, as_filter)
    return check


READ = {"git": _git, "gh": _gh, **{n: _plain(n) for n in READERS}}

# curl: one GET (or HEAD) of a listed URL. No option that writes a file, sets a method, a header, data or credentials,
# reads a config file or follows a redirect: the URL is the only place the request can go. `-q` is allowed only as
# the first argument, the one place curl reads it (it skips ~/.curlrc there).
CURL = Spec(flags={"-s", "-S", "-f", "-I", "-i", "--silent", "--show-error", "--fail", "--head", "--include"},
            values={"-m": _digits, "--max-time": _digits}, cluster="sSfIi", min_pos=1, max_pos=1)
FETCH_URL = re.compile(r"https://[A-Za-z0-9.-]+(?::\d+)?(?:/[A-Za-z0-9._~/-]*)?")


def _curl(args, fetch_urls):
    if not fetch_urls:
        raise Refuse("`curl` is not allowed here (no fetch_urls in the catalog)")
    if args[:1] == ["-q"]:
        args = args[1:]
    check_args("curl", CURL, args, dash_positional=False,
               positional=lambda v: v in fetch_urls)


# After a run_commands prefix: paths and test selectors only (`tests/test_x.py::test_y[a]`), never an option or an
# assignment; an option the operator wants is part of the prefix.
RUN_ARG = re.compile(r"[A-Za-z0-9_./:\[\]-]+")


# --- parsing ---------------------------------------------------------------------------------------------------

def pipeline(command, allow_first=()):
    """The command as a list of segments (each a list of words); raise Refuse on anything outside rule 1-2."""
    if len(command.encode("utf-8", "surrogatepass")) > MAX_BYTES:
        raise Refuse(f"the command is longer than {MAX_BYTES} bytes")
    text = REDIRECT.sub(" ", command)
    quote, pipes = None, 0
    for i, c in enumerate(text):
        if quote:
            if c == quote:
                quote = None
            elif c in (NEVER_QUOTED if quote == "'" else NEVER_DOUBLE) \
                    or (quote == '"' and c == "\\" and text[i + 1:i + 2] in DOUBLE_ESCAPED | {""}):
                raise Refuse(f"the character {c!r} is not allowed (it expands or chains commands)")
        elif c in "'\"":
            quote = c
        elif c == "|":
            pipes += 1
        elif c in FORBIDDEN:
            raise Refuse(f"the character {c!r} is not allowed (it expands or chains commands)")
    if quote:
        raise Refuse("unbalanced quote")
    lex = shlex.shlex(text, posix=True, punctuation_chars="|()")
    lex.whitespace, lex.whitespace_split, lex.commenters = " \t", True, ""
    try:
        words = list(lex)
    except ValueError as e:
        raise Refuse(f"cannot split the command ({e})") from None
    if len(words) > MAX_WORDS:
        raise Refuse(f"the command has more than {MAX_WORDS} words")
    segments, cur = [], []
    for w in words:
        if w == "|":
            segments.append(cur)
            cur = []
        elif w and set(w) <= set("|()"):
            raise Refuse(f"`{w}` is not allowed: one pipeline, no `||`, `&&` or subshells")
        else:
            cur.append(w)
    segments.append(cur)
    # shlex gives a quoted `'|'` back as a bare `|`: the guard would split there while the shell passes it to the
    # first command, whose options then go unchecked. Every `|` word must be one the shell sees as a pipe.
    if len(segments) - 1 != pipes:
        raise Refuse("a `|` in quotes standing as a word of its own is not allowed")
    if any(not s for s in segments):
        raise Refuse("an empty command or pipeline step")
    for i, s in enumerate(segments):
        if not BARE.fullmatch(s[0]) and not (i == 0 and s[0] in allow_first):
            raise Refuse(f"the command word {s[0]!r} must be a bare name (no path, no assignment)")
    return segments


def _check_filters(segments):
    for s in segments[1:]:
        if s[0] not in FILTERS:
            raise Refuse(f"`{s[0]}` is not an allowed filter after `|` ({', '.join(sorted(FILTERS))})")
        READ[s[0]](s[1:], True)


def _run_arg_ok(w):
    return w == "--" or (not w.startswith("-") and "=" not in w and RUN_ARG.fullmatch(w) is not None)


# A pnpm workspace scope before the prefix picks which package's own scripts run: a package name or a relative path
# inside the work tree, never one of pnpm's filter selectors (`...`, `!`, `{dir}`, `[ref]`).
PNPM_PKG = re.compile(r"@?[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_.-]+)?")
PNPM_DIR = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]*")
PNPM_SCOPES = {"--filter": PNPM_PKG, "-F": PNPM_PKG, "-C": PNPM_DIR, "--dir": PNPM_DIR}


def _unscoped(first):
    """`pnpm <scope> <value> ... rest` as `pnpm rest`; anything else as it is. A bad value raises Refuse."""
    if first[:1] != ["pnpm"]:
        return first
    i = 1
    while i < len(first) and first[i] in PNPM_SCOPES:
        v = first[i + 1] if i + 1 < len(first) else ""
        if not PNPM_SCOPES[first[i]].fullmatch(v) or ".." in v or set(v) <= {"."}:
            raise Refuse(f"`pnpm {first[i]} {v}`: a scope is a package name or a relative path inside the work tree")
        i += 2
    return ["pnpm", *first[i:]]


def _matches_run(first, prefixes):
    """Whether the first command is a project command: some prefix word for word, then only paths and selectors."""
    bad = None
    # a prefix may hold a scope itself (`pnpm -C packages/api test`): the command as written first, then unscoped
    if any(first[:len(p)] == p and all(_run_arg_ok(w) for w in first[len(p):]) and p[0] != "make" for p in prefixes):
        return True
    first = _unscoped(first)
    for p in prefixes:
        if first[:len(p)] == p:
            rest = first[len(p):]
            # make: a word after the prefix is another target, which can run anything; only the listed one runs.
            word = rest[0] if rest and p[0] == "make" else next((w for w in rest if not _run_arg_ok(w)), None)
            if word is None:
                return True
            bad = bad or (word, " ".join(p))
    if bad:
        raise Refuse(f"`{bad[0]}` after `{bad[1]}`: a project command takes only paths and test selectors after its "
                     "prefix (options belong in run_commands)")
    return False


GIT_C_PATH = re.compile(r"/[A-Za-z0-9_./-]*")


def _under(path, root):
    return path == root or path.startswith(root.rstrip("/") + "/")


def _pointer(path):
    """The path git reads from a pointer file (a work tree's `.git`, an entry's `gitdir`): the whole content without
    its trailing CR and LF, as git reads it. None for more than 4 KiB, a second line or whitespace at either edge."""
    with open(path, "rb") as f:
        raw = f.read(4097)
    text = raw.decode("utf-8").rstrip("\r\n")
    if len(raw) > 4096 or not text or "\n" in text or "\r" in text or text != text.strip():
        return None
    return text


# git subcommands that never refresh or write the index, so no hook runs (core.hooksPath does not matter for them).
GIT_HOOK_FREE = {"log", "show", "rev-parse", "rev-list", "cat-file", "ls-tree", "merge-base", "describe", "name-rev",
                 "diff-tree"}


def git_c_problem(d, git_roots, git_repos, sub=None):
    """Why `git -C <d>` is refused, else None. The directories allowed are the trusted repositories themselves (a
    `.git` directory) and their linked work trees (`git worktree add`) under a trusted root: `<d>/.git` is a plain
    file `gitdir: <repo>/.git/worktrees/<name>` whose own `gitdir` names `<d>/.git` back. Either way git reads the
    trusted repository's config. A path through a symlink is refused: the path given is the path checked. A
    submodule's config is its own: keep repositories with submodules out of `git_repos`, or trust their work trees."""
    if not (git_roots and git_repos):
        return "`git -C` is not allowed here (no git roots and repositories in the catalog)"
    if GIT_C_PATH.fullmatch(d) is None:
        return "`git -C` takes an absolute path of letters, digits and `_./-`"
    real = os.path.realpath(d)
    if real != os.path.normpath(d):
        return f"`git -C {d}` goes through a symlink: name the real path"
    dotgit = os.path.join(real, ".git")
    if any(real == os.path.realpath(r) for r in git_repos):
        if os.path.islink(dotgit) or not os.path.isdir(dotgit):
            return f"`git -C {d}`: the repository's .git is not a directory"
        return None if sub in GIT_HOOK_FREE else hooks_problem(d, real, dotgit)
    if not any(_under(real, os.path.realpath(r)) for r in git_roots):
        return f"`git -C {d}` is outside the allowed roots"
    try:
        if os.path.islink(dotgit) or not os.path.isfile(dotgit):
            raise OSError
        first = _pointer(dotgit)
    except (OSError, UnicodeDecodeError):
        first = None
    if first is None or not first.startswith("gitdir: ") or first[len("gitdir: "):] != first[len("gitdir: "):].strip():
        return f"`git -C {d}`: not a linked work tree (its .git is not a gitdir file)"
    gitdir = os.path.realpath(os.path.join(real, first[len("gitdir: "):]))
    for repo in git_repos:
        wts = os.path.join(os.path.realpath(repo), ".git", "worktrees")
        if os.path.dirname(gitdir) == wts and os.path.isdir(os.path.join(os.path.realpath(repo), ".git")):
            # The entry's back-pointer, which git writes, must name this directory: a copied .git file would make
            # a planted directory the work tree of the trusted index (its submodules then run their own config).
            try:
                back = _pointer(os.path.join(gitdir, "gitdir"))
            except (OSError, UnicodeDecodeError):
                back = None
            if back is None:
                return f"`git -C {d}`: the work tree's entry in {repo} cannot be read"
            if os.path.realpath(os.path.join(gitdir, back)) != dotgit:     # relative: from the entry
                return f"`git -C {d}`: not the work tree its entry in {repo} names"
            if sub in GIT_HOOK_FREE:
                return None
            return hooks_problem(d, real, os.path.join(os.path.realpath(repo), ".git"))
    return f"`git -C {d}`: not a work tree of an allowed repository"


def hooks_problem(d, real, common):
    """Why the hooks of `git -C <d>` are not the trusted repository's own, else None. Git runs hooks on reads too
    (`post-index-change` when `git status` refreshes the index), and `core.hooksPath` outside the repository's .git
    (`.githooks` in the work tree, as one project has it) runs whatever the checked-out branch holds, the reviewed
    change included. Git itself reads the value, from every scope and include; anything it cannot say is refused."""
    import subprocess       # only on this path: the guard runs before every Bash call
    try:
        r = subprocess.run(["git", "-C", real, "config", "--get-all", "core.hooksPath"], capture_output=True,
                           text=True, timeout=5, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return f"`git -C {d}`: cannot read core.hooksPath"
    if r.returncode == 1 and not r.stdout:
        return None
    if r.returncode != 0:
        return f"`git -C {d}`: cannot read core.hooksPath"
    base = os.path.realpath(common)
    for value in r.stdout.splitlines():
        path = os.path.realpath(os.path.join(real, os.path.expanduser(value)))     # relative: from the work tree
        if not _under(path, base):
            return f"`git -C {d}`: core.hooksPath {value!r} is outside the repository's .git (its hooks would run)"
    return None


# jq's `env` (and `$ENV`, refused anyway by `$`) prints the agent's whole environment, tokens included, into its
# transcript. The word is refused wherever it stands in a jq program, a field named `env` included.
JQ_ENV = re.compile(r"\b(env|ENV)\b")
# A module (`include "x"; p`, `import "x" as d;`) loads jq code from a file in the reviewed tree, and that file's
# `def p: env;` is never on the command line for JQ_ENV to see (review of 08a218d). Its words are refused the same way.
JQ_MODULE = re.compile(r"\b(include|import|modulemeta|get_search_list)\b")


def jq_env_problem(segments):
    """Why a jq program in the pipeline (jq's own, or gh's `-q`/`--jq`) can print the environment, else None."""
    for seg in segments:
        progs = []
        if seg[0] == "jq":
            progs = [a for a in seg[1:] if not a.startswith("-")]
        elif seg[0] == "gh":
            for i, a in enumerate(seg):
                if a in ("-q", "--jq") and i + 1 < len(seg):
                    progs.append(seg[i + 1])
                elif a.startswith("--jq="):
                    progs.append(a[len("--jq="):])
                elif a.startswith("-q") and len(a) > 2:     # pflag: `-qPROG` and `-q=PROG` (refused anyway as options)
                    progs.append(a[2:].removeprefix("="))
        if any(JQ_ENV.search(p) for p in progs):
            return "a jq program with `env` prints the whole environment (tokens included): not allowed"
        if any(JQ_MODULE.search(p) for p in progs):
            return "a jq program that loads a module can run code the guard never reads (`env` included): not allowed"
    return None


def review_scope_problem(segments, hk_bin):
    """Why a call of `herdr-kit review scope` is refused, or None. Only `<hk_bin> review scope <abs project>
    [--pr N] <paths>`, alone in its pipeline: the reviewer asks which files the PR gate reviews."""
    words = segments[0]
    if len(segments) != 1:
        return "`review scope` runs alone, without a pipe"
    if words[1:3] != ["review", "scope"] or len(words) < 4 or not GIT_C_PATH.fullmatch(words[3]):
        return f"only `{hk_bin} review scope <absolute project path> [--pr N] <files>` runs here"
    rest = words[4:]
    if "--pr" in rest:      # argparse takes `--pr N` anywhere after the project, once
        k = rest.index("--pr")
        if k + 1 >= len(rest) or not rest[k + 1].isdigit():
            return "`--pr` takes a PR number"
        rest = rest[:k] + rest[k + 2:]
    bad = next((w for w in rest if not _run_arg_ok(w)), None)
    return f"`{bad}`: `review scope` takes only file paths after the project" if bad else None


def run_wrapper_problem(segments, prefixes, git_roots, git_repos):
    """Why `<herdr-kit> agents run <dir> <project command>` is refused, else None. The directory is checked as for
    `git -C` (the project's tests may run git, which runs the work tree's hooks), the command as a `run_commands`
    one."""
    words = segments[0]
    if len(words) < 5:
        return "`agents run` takes a directory and then a project command after the directory"
    if why := git_c_problem(words[3], git_roots, git_repos):
        return why.replace("`git -C", "`agents run")
    if not _matches_run(words[4:], prefixes):
        return f"`{' '.join(words[4:])}` is not one of the project commands (run_commands)"
    return None


def check_bash(command, run_commands=(), git_roots=(), git_repos=(), review_scope=None, fetch_urls=(),
               gh_wrapper=None, run_wrapper=None):
    """None when `command` is allowed; else why it is refused."""
    try:
        own = tuple(b for b in (review_scope, gh_wrapper, run_wrapper) if b)
        segments = pipeline(command, own)
        first = segments[0]
        if gh_wrapper and (first[:1] == ["gh"] or first[:2] == ["command", "gh"]):
            # plain `gh` may be a shell function that asks 1Password for the operator's biometrics, or hold the
            # session's expired token: the agent's gh calls go through the wrapper only
            raise Refuse(f"run gh as `{gh_wrapper} agents gh <gh arguments>` (the read-only token), not plain `gh`")
        prefixes = [p.split() for p in run_commands]
        if first[0] in own:
            if run_wrapper and first[0] == run_wrapper and first[1:3] == ["agents", "run"]:
                if why := run_wrapper_problem(segments, prefixes, git_roots, git_repos) or jq_env_problem(segments):
                    raise Refuse(why)
                _check_filters(segments)
                return None
            if gh_wrapper and first[0] == gh_wrapper and first[1:3] == ["agents", "gh"]:
                # `hk agents gh` runs gh with the catalog's read-only token: the same checks as a plain `gh` call.
                segments[0] = ["gh", *first[3:]]
            elif review_scope and first[0] == review_scope and (first[0] != gh_wrapper or first[1:2] == ["review"]):
                why = review_scope_problem(segments, review_scope)
                if why:
                    raise Refuse(why)
                return None
            else:
                raise Refuse("only " + " and ".join(f"`{b} {w}`" for b, w in (
                    (run_wrapper, "agents run <dir> <project command>"), (gh_wrapper, "agents gh <gh arguments>"),
                    (review_scope, "review scope <project> <files>")) if b) + " run here")
        if segments[0][:1] == ["command"] and segments[0][1:2] in (["gh"], ["git"]):
            # `gh` can be a shell function (a 1Password plugin); `command gh` runs the binary, under the same checks.
            segments[0] = segments[0][1:]
        if why := jq_env_problem(segments):
            raise Refuse(why)
        if segments[0][:2] == ["git", "-C"]:
            why = git_c_problem(segments[0][2] if len(segments[0]) > 2 else "", git_roots, git_repos,
                                segments[0][3] if len(segments[0]) > 3 else None)
            if why:
                raise Refuse(why)
            segments[0] = ["git", *segments[0][3:]]
        if _matches_run(segments[0], prefixes):
            pass
        elif segments[0][0] == "curl":
            _curl(segments[0][1:], fetch_urls)
        else:
            fn = READ.get(segments[0][0])
            if fn is None:
                raise Refuse(f"`{segments[0][0]}` is not on the read-only allowlist")
            fn(segments[0][1:], False)
        _check_filters(segments)
    except Refuse as e:
        return str(e)
    except RecursionError:      # pragma: no cover - nothing here recurses; belt and braces
        return "cannot parse the command"
    return None


def prefix_problem(prefix):
    """Why a `run_commands` prefix is unusable (it must pass rule 1 and start with a bare command), else None."""
    if not isinstance(prefix, str) or not prefix.strip():
        return "an empty prefix"
    try:
        segs = pipeline(prefix)
    except Refuse as e:
        return str(e)
    if len(segs) != 1 or " ".join(segs[0]) != " ".join(prefix.split()):
        return "a prefix is plain words, without quotes or pipes"
    return None


# --- hook ------------------------------------------------------------------------------------------------------

AGENT_TOOLS = {"Agent", "Task"}
AGENT_KEYS = {"subagent_type", "prompt", "description", "model", "effort", "run_in_background"}  # no name, team_name


def _refuse(text):
    print(PREFIX + text, file=sys.stderr)
    return 2


def main(stdin=sys.stdin, read_only=False, spawn_only=None, run_commands=None, git_roots=(), git_repos=(),
         review_scope=None, fetch_urls=(), gh_wrapper=None, run_wrapper=None):
    """Exit code for one PreToolUse event: 0 allows, 2 refuses (one stderr line)."""
    if not read_only and not spawn_only:
        return _refuse("give --read-only or --spawn-only <names>; refusing")
    if (run_commands or git_roots or git_repos or review_scope or fetch_urls or gh_wrapper or run_wrapper) \
            and not read_only:
        return _refuse("--run-command, --git-root, --git-repo, --review-scope, --fetch-url, --gh-wrapper and "
                       "--run-wrapper need --read-only; refusing")
    bad = next((u for u in fetch_urls or () if not FETCH_URL.fullmatch(u)), None)
    if bad is not None:
        return _refuse(f"bad --fetch-url {bad!r}: an https URL of letters, digits and ._~/-; refusing")
    if review_scope is not None and not (review_scope.startswith("/") and GIT_C_PATH.fullmatch(review_scope)):
        return _refuse(f"bad --review-scope {review_scope!r}: an absolute path to herdr-kit; refusing")
    if gh_wrapper is not None and not (gh_wrapper.startswith("/") and GIT_C_PATH.fullmatch(gh_wrapper)):
        return _refuse(f"bad --gh-wrapper {gh_wrapper!r}: an absolute path to herdr-kit; refusing")
    if run_wrapper is not None and not (run_wrapper.startswith("/") and GIT_C_PATH.fullmatch(run_wrapper)):
        return _refuse(f"bad --run-wrapper {run_wrapper!r}: an absolute path to herdr-kit; refusing")
    if run_wrapper is not None and not run_commands:
        return _refuse("--run-wrapper needs --run-command (the project commands it may run); refusing")
    for p in run_commands or ():
        why = prefix_problem(p)
        if why:
            return _refuse(f"bad --run-command {p!r}: {why}; refusing")
    try:
        event = json.loads(stdin.read() or "null")
    except ValueError:
        event = None
    if not isinstance(event, dict) or not isinstance(event.get("tool_name"), str):
        return _refuse("cannot read the hook input, so the tool call is refused")
    tool, tool_input = event["tool_name"], event.get("tool_input")
    if tool == "Bash" and read_only:
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        if not isinstance(command, str):
            return _refuse("Bash call without a command string; refused")
        why = check_bash(command, run_commands or (), git_roots, git_repos, review_scope, tuple(fetch_urls or ()),
                         gh_wrapper, run_wrapper)
        if why:
            return _refuse(f"read-only allowlist: {why}. {WAY_OUT}")
        return 0
    if tool in AGENT_TOOLS and spawn_only:
        if not isinstance(tool_input, dict):
            return _refuse("Agent call without tool_input; refused")
        extra = sorted(set(tool_input) - AGENT_KEYS)
        if extra:
            return _refuse(f"spawn_only rule: tool_input key(s) {', '.join(extra)} are not allowed here "
                           "(no isolation or other spawn options); spawn without them")
        kind = tool_input.get("subagent_type") or "general-purpose"
        if kind not in spawn_only:
            return _refuse(f"spawn_only rule: subagent_type {kind!r} is not allowed here; spawn one of "
                           f"{', '.join(spawn_only)} (pass subagent_type)")
        return 0
    return 0


def run(argv):
    """`hk agents guard [--read-only] [--run-command <prefix>]... [--git-root <dir>]... [--git-repo <dir>]...
    [--review-scope <herdr-kit>] [--fetch-url <url>]... [--gh-wrapper <herdr-kit>] [--run-wrapper <herdr-kit>]
    [--spawn-only a,b]` without argparse, so the hook stays fast."""
    read_only, spawn_only, runs, scope_bin, gh_bin, run_bin, urls, i = False, None, [], None, None, None, [], 0
    paths = {"--git-root": [], "--git-repo": []}
    while i < len(argv):
        a = argv[i]
        if a == "--read-only":
            read_only = True
        elif a in paths and i + 1 < len(argv) and argv[i + 1].startswith("/"):
            i += 1
            paths[a].append(argv[i])
        elif a in ("--spawn-only", "--run-command") and i + 1 < len(argv):
            i += 1
            if a == "--run-command":
                runs.append(argv[i])
            else:
                spawn_only = [n.strip() for n in argv[i].split(",") if n.strip()]
        elif a == "--fetch-url" and i + 1 < len(argv):
            i += 1
            urls.append(argv[i])
        elif a == "--review-scope" and i + 1 < len(argv):
            i += 1
            scope_bin = argv[i]
        elif a == "--gh-wrapper" and i + 1 < len(argv):
            i += 1
            gh_bin = argv[i]
        elif a == "--run-wrapper" and i + 1 < len(argv):
            i += 1
            run_bin = argv[i]
        elif a.startswith("--spawn-only="):
            spawn_only = [n.strip() for n in a.split("=", 1)[1].split(",") if n.strip()]
        else:
            return _refuse(f"unknown or incomplete argument {a!r}; refusing")
        i += 1
    return main(sys.stdin, read_only, spawn_only, runs, paths["--git-root"], paths["--git-repo"], scope_bin, urls,
                gh_bin, run_bin)
