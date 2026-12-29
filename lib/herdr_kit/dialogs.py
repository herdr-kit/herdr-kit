# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Permission dialogs that stop unattended agents (since 0.10.3, `[dialogs] watch`, off by default).

Some Claude Code dialogs are shown even under bypassPermissions (e.g. "This shell -c script runs rm and could
not be checked"), and an agent nobody watches then waits for hours. The guards that refuse such commands before
the dialog are enumerations, so some get through. This sensor makes every one that gets through visible: when
the daemon sees a Claude agent `blocked`, it reads the pane once per dialog, writes the dialog (header, reason,
question and the command, with secrets redacted) to a corpus file (mode 0600, records older than
`retention_days` dropped), and sends one line to the `report_to` agent of that session. It never answers a
dialog: that stays with the person at the terminal.
"""
import hashlib
import json
import os
import re
from pathlib import Path

from . import herdr, i18n

QUESTION = re.compile(r"^\s*(Do you want to [^\n?]*\?)[^\n]*$", re.M)      # a countdown may follow
CHIP = re.compile(r"^\s*(?:←\s+)?([☐☒] [^\n]*?)\s*$", re.M)                # the tab row of an AskUserQuestion dialog
OPTION = re.compile(r"^\s*(?:❯\s*)?\d+\.\s+(.+?)\s*$")
COUNTDOWN = re.compile(r"^\s*⚠ .*automatically deny")
SEPARATOR = re.compile(r"^\s*[╌─━┄┈]{8,}\s*$")
BAR = re.compile(r"^\s*│ ?")
COMMAND_MAX = 4000
SCREEN_LINES = 6
REPORT_CHARS = 80
TEXT_CHARS = 160
CONTROL = re.compile(r"[\x00-\x1f\x7f\u200e\u200f\u202a-\u202e\u2066-\u2069]")
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
REPORTS = {"permission": "report", "question": "question", "unknown": "unknown"}

# Values of assignments whose name says secret (a `$` reference is kept), then token shapes, then long
# opaque strings (a run of 40+ characters without separators, or with one stretch of 20+ between them, so
# paths like -Users-name-projects stay readable).
ASSIGN = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|PRIVATE_?KEY|CREDENTIALS?)"
                    r"[A-Za-z0-9_]*)=(?!\$)(\"[^\"]*\"|'[^']*'|[^\s;&|]+)", re.I)
SHAPES = [re.compile(p, re.S) for p in (
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)",
    r"AGE-SECRET-KEY-1[0-9A-Z]+",
    r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})",
    r"\bsk-[A-Za-z0-9_-]{20,}",
    r"\bxox[abposr]-[A-Za-z0-9-]{10,}",
    r"\bAKIA[0-9A-Z]{16}\b",
    r"\bops_[A-Za-z0-9_-]{20,}",
    r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}",
)]
# Secrets that are short or not token-shaped, recognised by what stands before them.
BEFORE = [re.compile(p, re.I) for p in (
    r"(\bbearer\s+)([^\s'\"]+)",
    r"(--(?:token|password|passwd|secret|api-key|apikey)[= ])(\"[^\"]*\"|'[^']*'|[^\s;&|]+)",
    r"(\b(?:mysql|mariadb|mysqladmin|mysqldump)\b[^\n;&|]*?\s-p)([^\s;&|]+)",
    # Shapes of screen text rather than commands: `key: value` and JSON pairs, URL credentials, Basic auth.
    r"(\b[\w-]*(?:token|secret|password|passwd|api[_-]?key|private[_-]?key|credentials?)[\w-]*[\"']?\s*[:=]\s*)"
    r"(?!\$)(\"[^\"\n]*\"|'[^'\n]*'|[^\s,;&|}]+)",
    r"(://[^/\s:@]+:)([^@\s/]+)(?=@)",
    r"(\bbasic\s+)([A-Za-z0-9+/=]{8,})",
)]
# Capability URLs, where the path itself is the secret. A random `/private_<token>` mixes upper and lower case, which
# a file or API name after `private_` rarely does, so no re.I here. Known limit: a token without both cases passes.
PATHS = [re.compile(p) for p in (
    r"((?:/|%2[Ff])private_)((?=[A-Za-z0-9_-]*[a-z])(?=[A-Za-z0-9_-]*[A-Z])[A-Za-z0-9_-]{16,})",
    r"(hooks\.slack\.com/services/)([A-Z0-9]+/[A-Z0-9]+/[A-Za-z0-9]{16,})",
    r"(/api/webhooks/\d{16,20}/)([A-Za-z0-9_-]{40,})",
    r"(api\.telegram\.org/(?:file/)?bot)(\d{6,12}:[A-Za-z0-9_-]{30,})",
)]
OPAQUE = re.compile(r"(?<![A-Za-z0-9+_=-])[A-Za-z0-9+_=-]{40,}(?![A-Za-z0-9+_=-])")


def fingerprint(secret):
    return f"[REDACTED:sha256:{hashlib.sha256(secret.encode()).hexdigest()[:8]}]"


def redact(text):
    text = ASSIGN.sub(lambda m: f"{m.group(1)}={fingerprint(m.group(2))}", text)
    for rx in BEFORE + PATHS:
        text = rx.sub(lambda m: m.group(1) + fingerprint(m.group(2)), text)
    for rx in SHAPES:
        text = rx.sub(lambda m: fingerprint(m.group(0)), text)

    def opaque(m):
        s = m.group(0)
        if s.startswith("[REDACTED") or max(len(p) for p in re.split(r"[-_]", s)) < 20:
            return s
        return fingerprint(s)
    return OPAQUE.sub(opaque, text)


def parse(screen):
    """{kind, header, reason, question, command} of the last dialog on the screen, or None without one. A
    permission dialog ("Do you want to …?") has kind "permission"; lines of its command block and of its reason
    lose the `│` gutter, an auto-deny countdown is not part of the reason, and a header or block top that scrolled
    away is left empty or partial. A question dialog (AskUserQuestion) has kind "question", its tab row as the
    header, its options joined with " | " as the reason and no command."""
    found = list(QUESTION.finditer(screen or ""))
    asked = parse_question(screen or "")
    if asked:
        at = asked.pop("_at")
        if not found or at >= found[-1].start() or found[-1].group(1).strip() in asked["question"]:
            return asked
    if not found:
        return None
    m = found[-1]
    lines = screen[:m.start()].splitlines()
    i = len(lines) - 1

    def skip_blank():
        nonlocal i
        while i >= 0 and not lines[i].strip():
            i -= 1
    skip_blank()
    reason = []
    while i >= 0 and lines[i].strip() and not SEPARATOR.match(lines[i]):
        if not COUNTDOWN.match(lines[i]):
            reason.append(BAR.sub("", lines[i]).strip())
        i -= 1
    skip_blank()
    block = []
    if i >= 0 and SEPARATOR.match(lines[i]):
        i -= 1
        while i >= 0 and not SEPARATOR.match(lines[i]):
            block.append(BAR.sub("", lines[i]).rstrip())
            i -= 1
    header = []
    if i >= 0:          # the opening separator: the header is the non-blank lines above it
        i -= 1
        while i >= 0 and lines[i].strip() and len(header) < 2:
            header.append(lines[i].strip())
            i -= 1
    return {"kind": "permission", "header": " — ".join(reversed(header)), "reason": " ".join(reversed(reason)),
            "question": m.group(1).strip(), "command": "\n".join(reversed(block)).strip()}


def parse_question(screen):
    """The last AskUserQuestion dialog with at least one option, its `_at` the screen offset of its question (a
    question asking "Do you want to …?" is still this dialog), or None."""
    found = list(CHIP.finditer(screen))
    if not found:
        return None
    m = found[-1]
    lines = screen[m.end():].splitlines()
    i = 0
    while i < len(lines) and not lines[i].strip():
        i += 1
    question = []
    while i < len(lines) and lines[i].strip() and not OPTION.match(lines[i]):
        question.append(lines[i].strip())
        i += 1
    options = [o.group(1) for o in map(OPTION.match, lines[i:]) if o]
    if not question or not options:
        return None
    return {"kind": "question", "header": m.group(1), "reason": " | ".join(options), "question": " ".join(question),
            "command": "", "_at": m.start()}


def clean(text, limit):
    """Pane text quoted in a report: one line, no terminal control or direction characters, no backticks or
    double quotes (they delimit the data), at most `limit` characters."""
    text = CONTROL.sub("", ANSI.sub("", text.replace("\n", " ")))
    return text.replace("`", "'").replace('"', "'").replace("„", "'").replace("”", "'")[:limit]


def tail(screen):
    """The last non-blank lines of a screen no parser recognised, for the record and the report."""
    return "\n".join([x.rstrip() for x in (screen or "").splitlines() if x.strip()][-SCREEN_LINES:])


def append(path, entry, now, retention_days):
    """Append one record (file mode 0600), dropping records older than the retention."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    from .compact import ts_of
    keep = []
    if path.exists():
        for line in path.read_text().splitlines():
            try:
                at = ts_of(json.loads(line).get("at"))
            except (ValueError, AttributeError):
                continue
            if at is not None and at >= now - retention_days * 86400:
                keep.append(line)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write("".join(x + "\n" for x in keep) + json.dumps(entry, ensure_ascii=False) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def observe(cfg, sname, agents, data, now, halted, send):
    """One pass over a session's Claude agents. `data` is the daemon state: data["_dialogs"] holds, per
    session/pane, the fingerprint of the dialog already recorded, and forgets it when the agent is not blocked."""
    st = cfg.dialogs
    if not st["watch"]:
        return
    seen = data.setdefault("_dialogs", {})
    names = {a.get("name") for a in agents}
    for ag in agents:
        pane, name = ag["pane_id"], ag.get("name") or ag["pane_id"]
        key = f"{sname}/{pane}"
        if ag.get("agent_status") != "blocked":
            seen.pop(key, None)
            continue
        screen = herdr.call(sname, "agent", "read", pane, "--source", "visible", check=False)
        screen = screen if isinstance(screen, str) else ""
        d = parse(screen) or {"kind": "unknown", "header": "", "reason": "", "question": "", "command": "",
                              "screen": tail(screen)}
        d = {k: redact(v) for k, v in d.items()}
        d["command"] = d["command"][:COMMAND_MAX]
        # The command and the question's own words name a dialog; digits around them (a countdown) do not.
        label = re.sub(r"\d+", "#", "\n".join((d["header"], d["reason"], d["question"])))
        mark = hashlib.sha256(f"{d['command']}\n{label}".encode()).hexdigest()[:16]
        if seen.get(key) == mark or not send:
            continue
        seen[key] = mark
        from .compact import iso
        append(st["corpus"], {"at": iso(now), "session": sname, "agent": name, "pane": pane, **d, "mark": mark},
               now, st["retention_days"])
        to = st["report_to"]
        if halted or not to or to == name or to not in names:
            continue
        excerpt = {"permission": d["command"], "question": d["reason"]}.get(d["kind"], d.get("screen", ""))
        text = i18n.message(f"dialogs.{REPORTS[d['kind']]}", cfg.ui["language"]).format(
            agent=name, session=sname, pane=pane, reason=clean(d["reason"] or d["question"] or "?", TEXT_CHARS),
            question=clean(d["question"], TEXT_CHARS), command=clean(excerpt, REPORT_CHARS), corpus=st["corpus"])
        try:
            herdr.prompt(sname, to, text, check=False, timeout=15)
        except herdr.InputHeld:     # the dialog is reported once: through the mailbox, which owes the wake
            from . import inbox
            try:
                inbox.send(f"{sname}/{to}", text, sender="herdr-kit", wake=True, system=True)
            except inbox.InboxError:
                pass
