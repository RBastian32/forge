"""Subcommands added by later parts of forge (run, findings, plan, watch, ...).

Kept apart from ``cli.py`` so that the state commands, which agents run many
times per bead, import as little as possible.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

Add = Callable[..., argparse.ArgumentParser]


def register(add: Any) -> None:
    """Register the remaining subcommands on the parser."""
