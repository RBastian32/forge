"""Run the real ``forge`` parser with the observability commands registered.

``cli_more.register`` is owned by the main session. This fixture adds the
commands of ``watch``, ``stats`` and ``eventscli`` to it, and does nothing for
a command that is already registered there, so it keeps working after the
main session has wired the modules in.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

import pytest

from forge import cli, cli_more


@pytest.fixture
def observability(monkeypatch: pytest.MonkeyPatch) -> None:
    from forge import eventscli, stats, watch

    original = cli_more.register

    def register(add: Callable[..., Any]) -> None:
        original(add)

        def tolerant(name: str, handler: Any, help: str) -> argparse.ArgumentParser:
            try:
                return add(name, handler, help)  # type: ignore[no-any-return]
            except argparse.ArgumentError:
                return argparse.ArgumentParser()  # already registered by the main session

        for module in (watch, stats, eventscli):
            module.register(tolerant)

    monkeypatch.setattr(cli_more, "register", register)
    _ = cli
