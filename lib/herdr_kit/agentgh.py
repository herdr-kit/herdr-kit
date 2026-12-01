# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk agents gh <gh arguments>`: a read-only `gh` call for a catalog agent (`gh_wrapper = true`), with the token the
catalog's `[gh_tokens]` names for the repository's owner.

A subagent keeps the environment its session started with. A project that mints a short-lived GitHub token per
command refreshes it in its own shell, so the subagent's `gh` answers 401 after about an hour. This command never
uses that token: it reads a read-only token from the keychain and runs `gh` from a fixed path, in an environment
built from a short allowlist (no proxy, CA, git or XDG variable of the caller), with a fresh empty gh config
directory as its working directory. The catalog and that directory come from the user's home directory as the
account database names it, not from the caller's HOME or XDG variables, which a checkout's tooling can set. The
arguments pass the same allowlist as a plain `gh` call in `hk agents guard`, here too, so the token never reaches a
write."""
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import agentguard

PREFIX = "hk agents gh: "
# gh from these directories only, never the caller's PATH, which can start with a directory of the checkout under
# review. /opt/homebrew/bin belongs to the user: code running as the user could replace gh there, but such code can
# read the keychain itself.
SAFE_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
KEEP_ENV = ("LANG", "LC_ALL", "LC_CTYPE", "TERM", "USER", "LOGNAME")
STALE_SECONDS = 3600


class Refused(Exception):
    pass


def _refuse(text):
    print(PREFIX + text, file=sys.stderr)
    return 2


def _home():
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def account_catalog():
    """The catalog `hk agents gh` reads: under the account's home directory, whatever HOME or XDG_CONFIG_HOME say."""
    return _home() / ".config" / "herdr-kit" / "agents.toml"


def _tmpdir():
    """The per-user temporary directory of the system (macOS), not the caller's TMPDIR."""
    try:
        return os.confstr("CS_DARWIN_USER_TEMP_DIR") or "/tmp"
    except (ValueError, OSError):
        return "/tmp"


def find_gh():
    for d in SAFE_PATH.split(":"):
        p = os.path.join(d, "gh")
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def keychain_secret(service):
    """The password of the keychain item `service`, or None. Kept in memory, never printed."""
    try:
        r = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", service, "-w"],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    secret = r.stdout.strip() if r.returncode == 0 else ""
    return secret or None


def _exec(path, argv, env):
    os.chdir(env["GH_CONFIG_DIR"])      # not the checkout: gh reads the git remote of its working directory
    os.execve(path, argv, env)


def owners(args):
    """The repository owners `args` names, lower-cased: the value of `-R`/`--repo` and every positional
    https://github.com/OWNER/... argument (`gh repo view` also takes OWNER/REPO). Values of other options are
    skipped as `hk agents guard` reads them, so `-q -R` or `--branch <url>` never names an owner."""
    out, i = [], 2
    while i < len(args):
        a = args[i]
        i += 1
        if a in ("-R", "--repo"):
            if i < len(args):
                out.append(args[i])
            i += 1
        elif a.startswith("--repo="):
            out.append(a[len("--repo="):])
        elif a in agentguard.GH.values:
            i += 1
        elif a.startswith("-"):
            continue
        elif a.startswith(agentguard.GH_URL):
            out.append(a[len(agentguard.GH_URL):])
        elif args[:2] == ["repo", "view"]:
            out.append(a)
    return [o.split("/", 1)[0].lower() for o in out]


def _config_dir(state):
    """A fresh 0700 directory for gh's config, under `state`; ones left by earlier calls (gh replaced the process
    that made them) are removed after an hour."""
    base = state / "gh"
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    now = time.time()
    for old in base.glob("call-*"):
        try:
            if now - old.stat().st_mtime > STALE_SECONDS:
                shutil.rmtree(old)
        except OSError:
            pass
    return tempfile.mkdtemp(prefix="call-", dir=base)


def _prepare(argv, read_secret, find_gh):
    """(gh path, argv, env) for the call, or Refused."""
    try:
        agentguard._gh(argv, False)
    except agentguard.Refuse as e:
        raise Refused(str(e)) from None
    if why := agentguard.jq_env_problem([["gh", *argv]]):
        raise Refused(why)
    names = set(owners(argv))
    if not names:
        raise Refused("name the repository: `-R OWNER/REPO` or a https://github.com/ URL")
    if len(names) > 1:
        raise Refused(f"two owners in one call ({', '.join(sorted(names))}); run one call per repository")
    owner = names.pop()
    if sys.platform != "darwin":
        raise Refused("needs the macOS keychain (security find-generic-password)")
    from . import agentcatalog
    home = _home()
    catalog = account_catalog()
    try:
        tokens = {k.lower(): v for k, v in agentcatalog.load_gh_tokens(catalog).items()}
    except agentcatalog.CatalogError as e:
        raise Refused(f"the catalog has errors: {e.errors[0]}") from None
    if not tokens:
        raise Refused(f"no [gh_tokens] in {catalog}")
    if owner not in tokens:
        raise Refused(f"no token for owner {owner!r} ({', '.join(sorted(tokens))})")
    gh = find_gh()
    if gh is None:
        raise Refused(f"gh not found in {SAFE_PATH}")
    service = tokens[owner].removeprefix("keychain:")
    secret = read_secret(service)
    if not secret:
        raise Refused(f"cannot read keychain item {service!r}")
    env = {k: os.environ[k] for k in KEEP_ENV if k in os.environ}
    cfg = _config_dir(home / ".local" / "state" / "herdr-kit")
    # GIT_CEILING_DIRECTORIES: gh never finds a git repository above its working directory (a home kept in git).
    env.update(HOME=str(home), TMPDIR=_tmpdir(), PATH=SAFE_PATH, GH_TOKEN=secret, GH_HOST="github.com",
               GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", GH_CONFIG_DIR=cfg,
               GIT_CEILING_DIRECTORIES=os.path.dirname(cfg))
    return gh, ["gh", *argv], env


def run(argv, read_secret=keychain_secret, execve=_exec, find_gh=find_gh):
    """Exit code 2 with one stderr line on a refusal; otherwise gh replaces this process."""
    try:
        return execve(*_prepare(argv, read_secret, find_gh))
    except Refused as e:
        return _refuse(str(e))
    except OSError as e:
        return _refuse(f"cannot run gh: {e.strerror or e}")
