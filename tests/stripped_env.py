# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""For tests that run a subprocess with a stripped environment."""

import os


def library_env() -> dict[str, str]:
    """What a stripped environment must keep for the interpreter to start: a Python from a toolcache (setup-python on a runner) is a
    shared-library build that finds libpython through LD_LIBRARY_PATH. Read when called, so a test can set it."""
    return {k: os.environ[k] for k in ("LD_LIBRARY_PATH",) if k in os.environ}
