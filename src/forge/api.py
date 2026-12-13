"""The library surface that every front end uses.

``Project`` bundles what a command needs: the loaded configuration, the
tracker and the state files. ``Result`` is what a command returns; the CLI
prints it as text or JSON, and an app would read the same fields.
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from forge import config as config_mod
from forge.beads import BdTracker, Tracker
from forge.config import Config
from forge.records import Store


@dataclass
class Result:
    ok: bool
    message: str = ""
    code: int = 0  # the process exit code; 0 when ok
    data: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {"ok": self.ok, "message": self.message, **self.data}

    @classmethod
    def fail(cls, message: str, code: int = 1, **data: Any) -> Result:
        return cls(False, message, code, data)


@dataclass
class SessionContext:
    """Who is calling: set by the dispatcher for every session it starts."""

    role: str = "human"
    bead: str = ""
    session: str = ""
    worktree: str = ""

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> SessionContext:
        env = dict(os.environ) if env is None else env
        return cls(
            role=env.get("FORGE_ROLE", "human"),
            bead=env.get("FORGE_BEAD", ""),
            session=env.get("FORGE_SESSION", ""),
            worktree=env.get("FORGE_WORKTREE", ""),
        )

    @property
    def in_session(self) -> bool:
        return bool(self.session)


@dataclass
class Project:
    cfg: Config
    tracker: Tracker
    store: Store
    # Only branch switches and retirements need exclusion, never the model or gate.
    checkout_lock: threading.Lock = field(
        default_factory=threading.Lock, init=False, repr=False, compare=False
    )

    def manages_coder(self, path: Path) -> bool:
        from forge import gitops

        cfg = self.cfg
        return any(
            not p.is_symlink()
            and p.resolve() == path
            and (p in cfg.coder_worktrees() or gitops.owns_worker(cfg.primary, p))
            for p in cfg.coder_worktrees(expanded=True)
        )

    @classmethod
    def open(cls, start: Path | None = None, *, actor: str | None = None) -> Project:
        """Load the forge.toml that applies to ``start`` (default: the cwd)."""
        cfg = config_mod.load(config_mod.find(start))
        return cls.for_config(cfg, actor=actor)

    @classmethod
    def for_config(
        cls, cfg: Config, *, actor: str | None = None, tracker: Tracker | None = None
    ) -> Project:
        who = actor or os.environ.get("BEADS_ACTOR") or "forge"
        return cls(
            cfg=cfg,
            tracker=tracker or BdTracker(cfg.primary, actor=who, backoff=_bd_backoff()),
            store=Store(cfg.state_dir),
        )


def _bd_backoff() -> float:
    """Seconds between retries when bd's database is locked (``FORGE_BD_BACKOFF``)."""
    try:
        return float(os.environ.get("FORGE_BD_BACKOFF", "2"))
    except ValueError:
        return 2.0
