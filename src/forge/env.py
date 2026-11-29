"""The environment that sessions and gates run with.

Built from an allow-list, so tokens never reach a session by accident:
``TELEGRAM_*``, ``GH_TOKEN``, API keys and everything not listed stay out.
"""

from __future__ import annotations

import fnmatch
import os
from collections.abc import Iterable, Mapping

ALLOW: tuple[str, ...] = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "LC_*",
    "TERM",
    "COLORTERM",
    "NO_COLOR",
    "TMPDIR",
    "TZ",
    "XDG_*",
    "UV_*",
    "CARGO_HOME",
    "RUSTUP_HOME",
    "GOPATH",
    "NVM_DIR",
    "PICO_SDK_PATH",
    "FORGE_*",
)

# Never passed, even when a project's env_pass names them.
SECRET: tuple[str, ...] = (
    "TELEGRAM_*",
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "GH_ENTERPRISE_TOKEN",
    "*_API_KEY",
    "*SECRET*",
    "*PASSWORD*",
    "AWS_*",
)


def _matches(name: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, p) for p in patterns)


def clean_env(
    source: Mapping[str, str] | None = None,
    *,
    extra_pass: Iterable[str] = (),
    add: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """A scrubbed copy of ``source`` (default: this process's environment).

    ``extra_pass`` adds names or patterns from the project's configuration;
    secrets stay out regardless. ``add`` is set last and is not filtered: it is
    how forge sets a session's own variables on purpose.
    """
    source = os.environ if source is None else source
    allow = (*ALLOW, *extra_pass)
    env = {
        name: value
        for name, value in source.items()
        if _matches(name, allow) and not _matches(name, SECRET)
    }
    if add:
        env.update(add)
    return env


def secrets_in(env: Mapping[str, str]) -> list[str]:
    """Names in ``env`` that look like secrets (for tests and `forge doctor`)."""
    return sorted(name for name in env if _matches(name, SECRET))
