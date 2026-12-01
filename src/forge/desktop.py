"""A notification on the Mac's own screen, for the few things worth interrupting for.

A terminal run has no page to look at, and Telegram is optional. So the
notices that carry a sound (a bead waits for you, the run has nothing left to
do) are also shown as a macOS notification. Nothing here can fail a run.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
from collections.abc import Callable
from typing import Any

SCRIPT = (
    "on run argv",
    'display notification (item 1 of argv) with title (item 2 of argv) sound name "Glass"',
    "end run",
)


def show(
    title: str,
    text: str,
    *,
    run: Callable[..., Any] = subprocess.run,
    platform: str = sys.platform,
) -> bool:
    """Show one notification. Returns whether it was sent to the system."""
    if platform != "darwin" or os.environ.get("FORGE_DESKTOP_NOTICES", "1") == "0":
        return False
    argv = ["osascript"]
    for line in SCRIPT:
        argv += ["-e", line]
    # The text travels as an argument, never as script source.
    argv += ["--", " ".join(text.split())[:240], title]
    with contextlib.suppress(Exception):
        run(argv, capture_output=True, timeout=5, check=False)
        return True
    return False
