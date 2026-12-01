# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`herdr-kit shell-init zsh|bash`: shell code evaluated from the rc file."""
import os
import shlex

from . import config as config_mod, herdr, update
from .reconcile import ROOT

SUBCOMMANDS = "init add remove up open start down status projects config doctor update version uninstall plugins"


def render(shell):
    bindir = str(ROOT / "bin")
    hk = shlex.quote(str(ROOT / "bin" / "herdr-kit"))
    out = [f"# herdr-kit shell integration ({shell})"]
    out.append(f'case ":$PATH:" in *":{bindir}:"*) ;; *) export PATH="{bindir}:$PATH" ;; esac')
    try:
        cfg = config_mod.load(check_paths=False)
        problem = ""
    except config_mod.ConfigError as e:
        cfg, problem = None, e.errors[0]
    if problem:
        out.append(f"echo {shlex.quote(f'herdr-kit: config error: {problem} (run: herdr-kit config)')} >&2")
    if cfg is None or cfg.shell.get("short_alias", True):
        out.append(f"hk() {{ {hk} \"$@\"; }}")
    if cfg:
        for s in cfg.sessions:
            if s.alias:
                out.append(f"{s.alias}() {{ {hk} open {shlex.quote(s.name)} \"$@\"; }}")
        # hup <session> <project…>: start agents without attaching (session may be a name, alias or suffix).
        if len(cfg.sessions) > 1:
            out.append(f"hup() {{ {hk} start --session \"$1\" \"${{@:2}}\"; }}")
        else:
            out.append(f"hup() {{ {hk} start \"$@\"; }}")
        # In a pane of a managed session, export the session env the server may have been started without
        # (e.g. after `herdr session attach` instead of `hk open`).
        if os.environ.get("HERDR_ENV") == "1":
            s = cfg.session(herdr.current_session() or "")
            for k, v in (s.env.items() if s else ()):
                if not os.environ.get(k):
                    out.append(f"export {k}={shlex.quote(v)}")
        if cfg.feature("auto_update") and update.is_managed() and update.due() and update.auto_env_ok():
            bg = "&!" if shell == "zsh" else "& disown 2>/dev/null"
            out.append(f"( {hk} update --auto >/dev/null 2>&1 {bg} ) 2>/dev/null")
    notice = update.pop_notice()
    if notice:
        out.append(f"echo {shlex.quote(notice)} >&2")
    if shell == "zsh":
        names = " ".join(s.name for s in cfg.sessions) if cfg else ""
        out.append(f'''_herdr_kit() {{
  if (( CURRENT == 2 )); then compadd -- {SUBCOMMANDS}
  else case $words[2] in
    open|up|down|start) compadd -- {names} all ;;
    migrate) compadd -- {names} ;;
    remove) compadd -- $({hk} projects --names 2>/dev/null) ;;
    plugins) compadd -- list add remove sync ;;
    add) _files -/ ;;
  esac; fi
}}
(( $+functions[compdef] )) && {{ compdef _herdr_kit hk; compdef _herdr_kit herdr-kit; }}''')
    else:
        out.append(f"complete -W {shlex.quote(SUBCOMMANDS)} hk herdr-kit 2>/dev/null")
    return "\n".join(out) + "\n"
