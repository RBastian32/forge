"""Choosing where a job runs: tier, routing table, overrides, limits, local.

The route for a job comes from, in this order:

1. ``forge.toml``'s routing table for the role and the bead's tier;
2. a manual override the human set with ``forge route set`` (stored in
   ``.forge/state/routes.json``), which replaces the table entry;
3. balancing (``[schedule] balance``): the job goes to the provider with the
   most room left in its usage windows, and a check stays off the provider
   that wrote the code. A route set by hand is never moved;
4. a detour, when the chosen provider cannot be used right now: the local
   model's PC is down, or the provider is at a usage limit. forge then uses a
   configured fallback or waits, and always says so.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from forge import adaptive, spend
from forge.config import TIERS, Config, Route
from forge.ratelimit import Limits, format_wait, provider_of
from forge.records import Store, read_json

TIERED_ROLES = ("coder", "reviewer")
SINGLE_ROLES = ("judge", "planner", "classifier", "integration", "tester", "lead")
LOCAL_RECHECK = 60.0  # seconds a local health result is trusted
BALANCED_ROLES = ("coder", "reviewer", "judge", "integration", "tester")
# A job that is given a provider to avoid stays off it while another has room:
# the check of a bead (not the coder's provider), and the coder of a bead whose
# tests another provider wrote.
CROSSED_ROLES = ("reviewer", "judge", "integration", "coder")


@dataclass(frozen=True)
class Choice:
    """The route for one job, or the reason to wait."""

    route: Route | None  # None: do not start; wait until ``wait_until``
    source: str  # "config", "override", "fallback", "auto-swap", "local-down", "wait"
    note: str = ""  # said once in the log and to the human when it is not plain config
    wait_until: float | None = None
    provider: str = ""
    wanted: Route | None = None  # the route that would have been used without a detour

    advice: dict[str, Any] | None = None

    @property
    def uses_freehand(self) -> bool:
        """Includes a fallback taken on behalf of a FreeHand job."""
        return any(r is not None and r.engine == "freehand" for r in (self.route, self.wanted))


def overrides_path(cfg: Config) -> Path:
    return cfg.state_dir / "routes.json"


def load_overrides(cfg: Config) -> dict[str, Route]:
    data = read_json(overrides_path(cfg), {})
    result: dict[str, Route] = {}
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, dict):
                try:
                    result[key] = Route(
                        **{k: v for k, v in value.items() if k in Route.__annotations__}
                    )
                except TypeError:
                    continue
    return result


def table_route(cfg: Config, role: str, tier: str) -> Route:
    """The route forge.toml gives a role at a tier."""
    if role in TIERED_ROLES:
        tiered = cfg.routing.tier(tier if tier in TIERS else "standard")
        route = tiered.coder if role == "coder" else tiered.reviewer
    else:
        route = getattr(cfg.routing, role)
    return _named(cfg, route)


def _named(cfg: Config, route: Route) -> Route:
    """A local route without a model gets the configured local model, so that
    logs, notes and `forge route` name what really runs."""
    if route.engine == "claude-local" and not route.model:
        return Route(route.engine, cfg.local.model, route.effort, route.mode)
    return route


def base_route(cfg: Config, role: str, tier: str) -> tuple[Route, str]:
    """The table route or the human's override for it, and which it is."""
    overrides = load_overrides(cfg)
    for key in (f"{role}.{tier}", role):
        if key in overrides:
            wanted = overrides[key]
            table = table_route(cfg, role, tier)
            # An override names engine, model and effort; the review mode stays
            # the tier's.
            return _named(cfg, Route(wanted.engine, wanted.model, wanted.effort, table.mode)), (
                "override"
            )
    return table_route(cfg, role, tier), "config"


def local_health(cfg: Config, *, timeout: float = 3.0) -> tuple[bool, str]:
    """Is the local endpoint up, and does it have the model?"""
    base = cfg.local.base_url.rstrip("/")
    try:
        with urllib.request.urlopen(f"{base}/api/version", timeout=timeout) as resp:
            if resp.status != 200:
                return False, f"{base} answered {resp.status}"
        with urllib.request.urlopen(f"{base}/api/tags", timeout=timeout) as resp:
            tags: Any = json.loads(resp.read().decode() or "{}")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return False, f"{base} is not reachable ({getattr(exc, 'reason', exc)})"
    names = {str(m.get("name", "")) for m in tags.get("models", []) if isinstance(m, dict)}
    names |= {str(m.get("model", "")) for m in tags.get("models", []) if isinstance(m, dict)}
    model = cfg.local.model
    if model not in names and f"{model}:latest" not in names:
        return False, f"the model {model} is not on the local server"
    return True, "ok"


class Router:
    def __init__(
        self,
        cfg: Config,
        limits: Limits,
        *,
        health: Callable[[Config], tuple[bool, str]] = local_health,
        hot: Callable[[str], str] | None = None,
        headroom: Callable[[str], float | None] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.cfg = cfg
        self.limits = limits
        self._health = health
        self._hot = hot  # provider -> reason it is nearly full, or ""
        self._headroom = headroom  # provider -> room left for the time left, or None
        self._clock = clock
        self._local: tuple[float, bool, str] | None = None
        self._connect_tried = 0.0
        self._history = Store(cfg.state_dir)

    # ---- local ------------------------------------------------------------------
    def local_ok(self) -> tuple[bool, str]:
        now = self._clock()
        if self._local is not None and now - self._local[0] < LOCAL_RECHECK:
            return self._local[1], self._local[2]
        ok, why = self._health(self.cfg)
        command = self.cfg.local.connect_command.strip()
        if not ok and command and now - self._connect_tried > 300:
            # Try to bring the tunnel up, at most once every five minutes.
            self._connect_tried = now
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run(
                    ["bash", "-c", command],
                    timeout=30,
                    capture_output=True,
                    stdin=subprocess.DEVNULL,
                    check=False,
                )
            ok, why = self._health(self.cfg)
        self._local = (now, ok, why)
        return ok, why

    # ---- availability ----------------------------------------------------------
    def _blocked(self, route: Route) -> tuple[str, float | None]:
        """Why ``route`` cannot be used now ("" if it can), and until when."""
        now = self._clock()
        if route.engine == "claude-local":
            ok, why = self.local_ok()
            if not ok:
                return f"the local model is unavailable: {why}", now + LOCAL_RECHECK
        # Every provider can answer "too many requests", the local server too.
        provider = provider_of(route.engine)
        entry = self.limits.active(provider, now)
        if entry:
            until = float(entry["until"])
            return f"{provider} is at its usage limit for {format_wait(until - now)}", until
        return "", None

    # ---- balancing ----------------------------------------------------------------
    def stand_in(self, provider: str, role: str, tier: str, wanted: Route) -> Route:
        """The route on ``provider`` that does the job the table gives ``wanted``."""
        if provider == provider_of(wanted.engine):
            return wanted
        if provider == "claude":
            strong = tier == "hard" and role in ("coder", "integration")
            model = "claude-opus-5-5" if strong else "claude-sonnet-5-5"
            return Route("claude", model, wanted.effort or "medium", wanted.mode)
        return Route(provider, "", wanted.effort or "medium", wanted.mode)  # type: ignore[arg-type]

    def _installed(self, provider: str) -> bool:
        return shutil.which(self.cfg.engines.get(provider).bin or provider) is not None

    def balanced(self, role: str, tier: str, wanted: Route, avoid: str) -> Choice | None:
        """Another provider for this job, when balancing says so; else None."""
        plan = self.cfg.schedule
        home = provider_of(wanted.engine)
        if role not in BALANCED_ROLES or home not in plan.providers:
            return None  # the local model and Fireworks stay where the table puts them
        avoid = avoid if plan.cross_check and role in CROSSED_ROLES else ""
        if not plan.balance and not avoid:
            return None
        usable: list[tuple[float, Route, str]] = []
        for provider in plan.providers:
            if provider != home and not self._installed(provider):
                continue
            route = self.stand_in(provider, role, tier, wanted)
            if self._blocked(route)[0] or (self._hot and self._hot(provider)):
                continue
            room = self._headroom(provider) if self._headroom else None
            usable.append((1.0 if room is None else room, route, provider))
        others = [row for row in usable if row[2] != avoid and row[0] >= plan.cross_min_room]
        if avoid and others:
            usable = others
        elif not plan.balance:
            return None
        if not usable:
            return None
        here = next((row for row in usable if row[2] == home), None)
        best = max(usable, key=lambda row: (row[0], row[2] == home))
        if here is not None and (not plan.balance or best[0] < here[0] * (1.0 + plan.margin)):
            best = here  # not enough of a difference to move
        room, route, provider = best
        if provider == home:
            return None
        wrote = "the tests" if role == "coder" else "the code"
        why = (
            f"{avoid} wrote {wrote}, so the {role} runs elsewhere"
            if avoid == home
            else f"{provider} has the most room left"
        )
        return Choice(
            route, "balance", f"{why}: {route.label()} for the {role}", provider=provider,
            wanted=wanted,
        )  # fmt: skip

    def choose(
        self, role: str, tier: str = "standard", *, avoid: str = "", work_type: str = ""
    ) -> Choice:
        choice = self.standard(role, tier, avoid=avoid)
        return (
            self.consider(choice, tier, avoid=avoid, work_type=work_type)
            if role == "coder"
            else choice
        )

    def consider(
        self,
        choice: Choice,
        tier: str,
        *,
        avoid: str = "",
        work_type: str = "",
        preflight: Callable[[Route], str] | None = None,
    ) -> Choice:
        """Only an ordinary configured coder can be changed by history."""
        cfg = self.cfg
        plan = cfg.schedule
        if choice.source != "config" or not choice.route or plan.adaptive == "off":
            return choice
        home = choice.route
        tier = tier if tier in TIERS else "standard"
        alternatives = cfg.routing.tier(tier).coder_candidates
        if not alternatives:
            return choice
        history = adaptive.samples(self._history, tier, [home, *alternatives], work_type=work_type)
        scope = work_type or "tier"
        if work_type and (
            history[home].tasks < plan.adaptive_min_tasks
            or not any(history[r].tasks >= plan.adaptive_min_tasks for r in alternatives)
        ):
            history = adaptive.samples(self._history, tier, [home, *alternatives])
            scope = "tier"

        def unavailable(route: Route) -> str:
            provider = provider_of(route.engine)
            if plan.cross_check and provider == avoid:
                return "same account as tester"
            if not self._installed(route.engine):
                return "not installed"
            if cfg.engines.get(route.engine).sandbox != "on":
                return "sandbox disabled"
            if reason := self._blocked(route)[0]:
                return reason
            if self._hot and self._hot(provider):
                return "near usage limit"
            room = self._headroom(provider) if self._headroom else None
            if room is not None and room < plan.cross_min_room:
                return "little quota left"
            cap = spend._cap(cfg, provider)
            if route.engine in ("codex", "agy", "fw") and any(
                (cfg.budget.coder.max_usd, cfg.spend.per_bead_usd, cfg.spend.per_day_usd, cap)
            ):
                return "cannot enforce dollar limit"
            if cap:
                ledger = spend.Ledger(Path(cfg.spend.ledger).expanduser())
                if ledger.spent_today(self._clock()).get(provider, 0) >= cap:
                    return "daily budget reached"
            if preflight:
                return preflight(route)
            from forge import engines

            return engines.get(route.engine).preflight(cfg, route)

        best, advice = adaptive.recommend(history, plan.adaptive_min_tasks, unavailable)
        advice.update(mode=plan.adaptive, scope=scope, work_type=work_type)
        if best == home or plan.adaptive == "observe":
            return dataclasses.replace(choice, advice=advice)
        sample = history[best]
        note = (
            f"{tier} coder: {best.label()} had {sample.accepted} acceptances in "
            f"{sample.attempts} attempts, {sample.seconds_per_accept:.1f}s per acceptance"
        )
        return Choice(
            best, "adaptive", note, provider=provider_of(best.engine), wanted=home, advice=advice
        )

    def standard(self, role: str, tier: str = "standard", *, avoid: str = "") -> Choice:
        """``avoid``: the provider that wrote the code this job checks."""
        cfg = self.cfg
        wanted, source = base_route(cfg, role, tier)
        provider = provider_of(wanted.engine)
        if source != "override" and wanted.engine != "freehand":
            moved = self.balanced(role, tier, wanted, avoid)
            if moved is not None:
                return moved
        reason, until = self._blocked(wanted)
        if not reason:
            # How full the windows are only matters when there is somewhere to go.
            # A route the human set by hand is not swapped away for being nearly
            # full: only a hard limit routes around a manual override.
            swap = (
                cfg.rate_limits.on_limit == "fallback"
                and wanted.engine != "claude-local"
                and source != "override"
            )
            hot = self._hot(provider) if self._hot and swap else ""
            if hot:
                alt = self._fallback(role, exclude=provider, freehand=wanted.engine == "freehand")
                if alt is not None:
                    return Choice(
                        alt,
                        "auto-swap",
                        f"{provider} is nearly full ({hot}); using {alt.label()} for the {role}",
                        provider=provider_of(alt.engine),
                        wanted=wanted,
                    )
            return Choice(wanted, source, provider=provider)

        if wanted.engine == "claude-local":
            if cfg.local.fallback == "cloud":
                cloud = table_route(cfg, role, "standard")
                if cloud.engine == "claude-local":
                    cloud = Route(engine="claude", model="claude-sonnet-5-5", effort="medium")
                cloud = Route(cloud.engine, cloud.model, cloud.effort, wanted.mode)
                why2, until2 = self._blocked(cloud)
                if not why2:
                    return Choice(
                        cloud,
                        "local-down",
                        f"{reason}; using {cloud.label()} instead",
                        provider=provider_of(cloud.engine),
                        wanted=wanted,
                    )
                reason, until, provider = why2, until2, provider_of(cloud.engine)
                wanted_for_fallback = cloud
            else:
                return Choice(None, "wait", f"{reason}; waiting for it", until, provider, wanted)
        else:
            wanted_for_fallback = wanted

        if cfg.rate_limits.on_limit == "fallback":
            alt = self._fallback(role, exclude=provider, freehand=wanted.engine == "freehand")
            if alt is not None:
                alt = Route(alt.engine, alt.model, alt.effort, wanted_for_fallback.mode)
                overridden = (
                    " (this replaces your route override for now)" if source == "override" else ""
                )
                return Choice(
                    alt,
                    "fallback",
                    f"{reason}; using {alt.label()} for the {role}{overridden}",
                    provider=provider_of(alt.engine),
                    wanted=wanted,
                )
        return Choice(None, "wait", f"{reason}; waiting", until, provider, wanted)

    def freehand_fallback(self, wanted: Route, problem: str) -> Choice | None:
        """A harness failure does not put the shared ChatGPT account on cooldown."""
        candidates = self.cfg.rate_limits.fallback.coder or [
            Route("codex", wanted.model, wanted.effort),
            self.stand_in("claude", "coder", "standard", wanted),
        ]
        caps = self.cfg.spend
        for alt in candidates:
            if self.cfg.engines.get(alt.engine).sandbox != "on":
                continue
            # Codex CLI has no per-session dollar stop.
            if alt.engine == "codex" and any(
                (
                    self.cfg.budget.coder.max_usd,
                    caps.per_day_usd,
                    caps.per_bead_usd,
                    caps.codex_day_usd,
                )
            ):
                continue
            if alt.engine not in ("codex", "claude") or not self._installed(alt.engine):
                continue
            if not self._blocked(alt)[0]:
                return Choice(
                    alt,
                    "fallback",
                    f"{problem}. Using {alt.label()} for the coder",
                    provider=provider_of(alt.engine),
                    wanted=wanted,
                )
        return None

    def _fallback(self, role: str, *, exclude: str, freehand: bool = False) -> Route | None:
        """The first configured fallback for ``role`` that can be used now."""
        key = "reviewer" if role == "integration" else role
        for alt in self.cfg.rate_limits.fallback.role(key):
            if freehand and (
                alt.engine != "claude"
                or self.cfg.engines.get(alt.engine).sandbox != "on"
                or not self._installed(alt.engine)
            ):
                continue
            if provider_of(alt.engine) == exclude:
                continue
            if not self._blocked(alt)[0]:
                return alt
        return None
