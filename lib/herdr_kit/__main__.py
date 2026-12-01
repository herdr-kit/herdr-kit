# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`python -m herdr_kit` (bin/herdr-kit runs this with a Python 3.11+ interpreter)."""
import sys

if __name__ == "__main__" and sys.argv[1:3] == ["agents", "guard"]:
    # The PreToolUse guard of read-only catalog agents: before every Bash call, so it skips the CLI's imports and
    # does not read the config.
    from herdr_kit import agentguard
    sys.exit(agentguard.run(sys.argv[3:]))
if __name__ == "__main__" and sys.argv[1:3] == ["agents", "gh"]:
    # A catalog agent's gh call: its arguments are gh's, which the CLI parser would reject.
    from herdr_kit import agentgh
    sys.exit(agentgh.run(sys.argv[3:]))
if __name__ == "__main__" and sys.argv[1:3] == ["agents", "run"]:
    # A catalog agent's project command (lint, tests) in the project's directory: the guard checked it already.
    from herdr_kit import agentrun
    sys.exit(agentrun.run(sys.argv[3:]))

if __name__ == "__main__" and sys.argv[1:3] in (["rules", "log"], ["rules", "guard"]):
    # InstructionsLoaded and PreToolUse hooks of every session: no CLI imports, no config. Neither fails a session;
    # the guard refuses with exit 2.
    import json

    from herdr_kit.rules import check
    try:
        event = json.loads(sys.stdin.read() or "null")
        if sys.argv[2] == "log":
            check.log_loaded(event if isinstance(event, dict) else {})
        elif why := check.guard(event):
            print(why, file=sys.stderr)
            sys.exit(2)
    except (ValueError, OSError):
        pass
    sys.exit(0)

from herdr_kit.cli import main  # noqa: E402

if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
