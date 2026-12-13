"""The one configuration file, ``forge.toml``.

The schema is the dataclasses below. ``load()`` reads a file, fills defaults,
and reports every problem with its key path in one ``ConfigError``. Unknown
keys are errors, so a typo is caught instead of silently ignored.
"""

from __future__ import annotations

import dataclasses
import os
import re
import tomllib
import typing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, get_args, get_origin

CONFIG_NAME = "forge.toml"

Tier = Literal["trivial", "standard", "hard"]
TIERS: tuple[Tier, ...] = ("trivial", "standard", "hard")
EngineName = Literal["claude", "claude-local", "fw", "codex", "agy", "freehand"]
ENGINES: tuple[str, ...] = ("claude", "claude-local", "fw", "codex", "agy", "freehand")
Effort = Literal["", "low", "medium", "high", "xhigh", "max"]
ReviewMode = Literal["gate", "quick", "standard", "full"]
ROLES: tuple[str, ...] = (
    "coder",
    "reviewer",
    "judge",
    "planner",
    "classifier",
    "tester",
    "lead",
)


class ConfigError(Exception):
    """Every problem found in a forge.toml, one per line."""

    def __init__(self, errors: list[str], path: Path | None = None) -> None:
        self.errors = errors
        self.path = path
        where = f"{path}: " if path else ""
        super().__init__("\n".join(f"{where}{e}" for e in errors))


_DURATION = re.compile(r"^(\d+)([smhd]?)$")
_UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_duration(text: str) -> int:
    """Seconds in ``90``, ``90s``, ``30m``, ``2h`` or ``1d``. ``0`` means no limit."""
    m = _DURATION.match(text.strip())
    if not m:
        raise ValueError(f"expected a whole number with an optional s, m, h or d (got {text!r})")
    return int(m.group(1)) * _UNITS[m.group(2)]


@dataclass(frozen=True)
class Route:
    """Where a job runs: engine, model and reasoning effort."""

    engine: EngineName = "claude"
    model: str = ""
    effort: Effort = ""
    mode: ReviewMode = "standard"  # only read for reviewer routes

    def label(self) -> str:
        harness = {"claude": "cc", "claude-local": "cc@local", "fw": "cc@fw"}.get(
            self.engine, self.engine
        )
        return f"{harness}/{self.model or self.engine + ' default'}"


@dataclass(frozen=True)
class TierRoutes:
    coder: Route = field(default_factory=Route)
    reviewer: Route = field(default_factory=Route)
    # Have the coder run Claude Code's /simplify (four review subagents) before
    # handing off, as loop-engineering did. Off by default: the coder reviews
    # its own diff once in the same session instead.
    simplify: bool = False
    # A review tool the reviewer must run first and report from, as the old
    # loop's review methods did: "/code-review" on Claude Code, "agy-review" on
    # agy. Empty: the reviewer reviews by its own reading (Codex's full review
    # uses `codex exec review` either way).
    review_skill: str = ""
    # Additional coder routes to compare with this tier's configured coder.
    coder_candidates: list[Route] = field(default_factory=list)


def _trivial() -> TierRoutes:
    return TierRoutes(
        coder=Route(engine="claude-local"),
        reviewer=Route(engine="claude", model="claude-sonnet-5-5", effort="low", mode="quick"),
    )


def _standard() -> TierRoutes:
    return TierRoutes(
        coder=Route(engine="claude", model="claude-sonnet-5-5", effort="medium"),
        reviewer=Route(engine="claude", model="claude-sonnet-5-5", effort="medium"),
    )


def _hard() -> TierRoutes:
    return TierRoutes(
        coder=Route(engine="claude", model="claude-opus-5-5", effort="high"),
        reviewer=Route(engine="codex", effort="high", mode="full"),
    )


@dataclass(frozen=True)
class Routing:
    trivial: TierRoutes = field(default_factory=_trivial)
    standard: TierRoutes = field(default_factory=_standard)
    hard: TierRoutes = field(default_factory=_hard)
    judge: Route = field(
        default_factory=lambda: Route(engine="claude", model="claude-opus-5-5", effort="medium")
    )
    planner: Route = field(
        default_factory=lambda: Route(engine="claude", model="claude-opus-5-5", effort="high")
    )
    classifier: Route = field(
        default_factory=lambda: Route(engine="claude", model="claude-haiku-5-5", effort="low")
    )
    # Writes a bead's tests before the coder starts ([tests] tester).
    tester: Route = field(
        default_factory=lambda: Route(engine="claude", model="claude-sonnet-5-5", effort="medium")
    )
    # Answers what would otherwise wait for the human ([lead]).
    lead: Route = field(
        default_factory=lambda: Route(engine="claude", model="claude-opus-5-5", effort="medium")
    )
    integration: Route = field(
        default_factory=lambda: Route(
            engine="claude", model="claude-opus-5-5", effort="high", mode="full"
        )
    )

    # A cheaper model for the first try at a standard bead whose tests were
    # written first: a model shortcut such as "haiku" ("": off). A failed gate,
    # a failed first review round or sessions that do not finish move the bead
    # to the tier's own coder. It applies when the coder would run on the same
    # provider anyway. Measured on six beads (BUILD_LOG.md): the same tests
    # passed, a quarter less cost per bead, about twice the coding time.
    ladder: str = "haiku"
    minimal_coder: bool = False  # Experimental shorter role instructions only.

    def tier(self, tier: str) -> TierRoutes:
        return typing.cast(TierRoutes, getattr(self, tier))


@dataclass(frozen=True)
class Project:
    name: str = ""
    bead_prefix: str = ""
    base: str = "main"
    human: str = ""
    gate: str = "uv run ruff check && uv run pytest -q"
    gate_timeout: str = "20m"
    # Run the gate on the base branch whenever it moved by anything other than
    # forge's own tested merge, and file the broken-main bug at once if it fails.
    gate_main: bool = True
    setup: str = "uv sync"
    facts: str = ""


@dataclass(frozen=True)
class Agents:
    """The bd assignee name of each role."""

    coder: str = "Ralph"
    reviewer: str = "Alice"
    judge: str = "Judge"
    planner: str = "Planner"
    tester: str = "Tess"
    lead: str = "Lead"


@dataclass(frozen=True)
class Ship:
    mode: Literal["local", "pr"] = "pr"
    github_account: str = ""
    pass_gh_token: bool = False
    # A new project gets its own GitHub repository of this kind ("off": none),
    # and in local mode forge pushes the base branch there after every merge.
    github: Literal["private", "public", "off"] = "private"
    push: bool = True


@dataclass(frozen=True)
class Slots:
    coder: int = 2
    reviewer: int = 1
    dynamic: bool = False
    max_coders: int = 8
    max_reviewers: int = 4

    @property
    def coder_limit(self) -> int:
        return self.max_coders if self.dynamic else self.coder

    @property
    def reviewer_limit(self) -> int:
        return self.max_reviewers if self.dynamic else self.reviewer


@dataclass(frozen=True)
class Worktrees:
    """Where the worktrees live. Explicit paths win over ``dir``."""

    dir: str = ""  # default: <primary>-forge beside the primary checkout
    coder: list[str] = field(default_factory=list)
    reviewer: str = ""
    merge: str = ""


@dataclass(frozen=True)
class Session:
    timeout: str = "2h"
    keep_awake: bool = True
    max_failures: int = 3
    kill_grace: str = "60s"


def _edit_tools() -> list[str]:
    return ["Bash", "Read", "Edit", "Write", "Glob", "Grep"]


@dataclass(frozen=True)
class Tools:
    """The Claude Code tools each role's session gets (``[engines.*] lean``).

    Every tool a session can call is described in its prompt, on every turn,
    so a role gets only what its work needs. An empty list means no tools: the
    judge and the classifier read their brief and answer.
    """

    coder: list[str] = field(default_factory=_edit_tools)
    planner: list[str] = field(default_factory=_edit_tools)
    # Write: a reviewer proves a finding with a new test file (it edits nothing).
    reviewer: list[str] = field(default_factory=lambda: ["Bash", "Read", "Write", "Glob", "Grep"])
    judge: list[str] = field(default_factory=list)
    classifier: list[str] = field(default_factory=list)
    tester: list[str] = field(default_factory=_edit_tools)
    # The lead reads the project and the plan; forge applies what it decides.
    lead: list[str] = field(default_factory=lambda: ["Read", "Glob", "Grep"])
    # The planning helper in the app: it reads the project and runs bd and
    # forge commands for the person; it does not edit files.
    helper: list[str] = field(default_factory=lambda: ["Bash", "Read", "Glob", "Grep"])

    def role(self, name: str) -> list[str]:
        """The tools of a role; a role this table does not know gets the coder's."""
        known = getattr(self, name, None)
        return list(self.coder if known is None else known)


@dataclass(frozen=True)
class Budget:
    max_turns: int = 60
    max_usd: float = 5.0


@dataclass(frozen=True)
class Budgets:
    coder: Budget = field(default_factory=lambda: Budget(max_turns=80, max_usd=6.0))
    reviewer: Budget = field(default_factory=lambda: Budget(max_turns=40, max_usd=3.0))
    judge: Budget = field(default_factory=lambda: Budget(max_turns=15, max_usd=1.5))
    planner: Budget = field(default_factory=lambda: Budget(max_turns=60, max_usd=8.0))
    classifier: Budget = field(default_factory=lambda: Budget(max_turns=3, max_usd=0.05))
    tester: Budget = field(default_factory=lambda: Budget(max_turns=40, max_usd=3.0))
    lead: Budget = field(default_factory=lambda: Budget(max_turns=30, max_usd=1.5))

    def role(self, role: str) -> Budget:
        return typing.cast(Budget, getattr(self, role))


@dataclass(frozen=True)
class Review:
    max_rounds: int = 3
    auto_follow_up: bool = True
    # A finding may block only when a test proves it. "require": a P0 without a
    # failing test is listed, not blocking. "warn": the test is run and recorded,
    # nothing is demoted. "off": as before, opinion only.
    require_repro: Literal["require", "warn", "off"] = "require"
    # How forge runs the reviewer's test file. Exit 0: the test passes; exit 1:
    # it fails (the proof); anything else: it could not run.
    repro_command: str = "uv run pytest -q -p no:cacheprovider {file}"
    # What the reviewer names a proving test. {bead} is the bead's id with
    # underscores, {round} the review round, {n} the reviewer's own count. A
    # path puts it in a folder: "test/host/review_{bead}_r{round}_{n}.cpp".
    repro_name: str = "test_review_{bead}_r{round}_{n}.py"
    repro_timeout: str = "5m"
    # From the second round: when every confirmed finding came with a test,
    # the round passes as soon as those tests pass, without a reviewer session.
    round2: Literal["repro", "session"] = "repro"
    # Failed review rounds before a bead moves up a tier. A trivial bead (the
    # local model) always moves up after the first; a confirmed finding on a
    # standard bead is a narrow fix, with the failing test in hand, that the
    # same model can make.
    promote_after: int = 2


@dataclass(frozen=True)
class Fallbacks:
    coder: list[Route] = field(default_factory=list)
    reviewer: list[Route] = field(default_factory=list)
    judge: list[Route] = field(default_factory=list)
    planner: list[Route] = field(default_factory=list)
    classifier: list[Route] = field(default_factory=list)

    def role(self, role: str) -> list[Route]:
        return typing.cast(list[Route], getattr(self, role, []))


@dataclass(frozen=True)
class RateLimits:
    on_limit: Literal["wait", "fallback"] = "wait"
    five_hour_threshold: float = 0.85
    weekly_threshold: float = 0.95
    agy_usage_probe: bool = False  # opt in to live router checks that may open a browser
    fallback: Fallbacks = field(default_factory=Fallbacks)


@dataclass(frozen=True)
class Schedule:
    """Spreading the work over the subscriptions, to get the most done before
    any of them runs out.

    With ``balance`` on, a coder, reviewer or judge job goes to the provider
    that has the most room left for the time its usage windows still run. The
    routing table says what kind of model a tier needs; the other providers
    stand in with their default model at the same effort. ``cross_check`` keeps
    the reviewer and the judge off the provider that wrote the code whenever
    another one has room: a model is a weaker check of its own family's work.
    A route set by hand (``forge route set``) is never moved.
    """

    balance: bool = True
    cross_check: bool = True
    providers: list[str] = field(default_factory=lambda: ["claude", "codex", "agy"])
    # How much more room another provider must have before a job leaves the
    # provider the routing table names (0.25: a quarter more).
    margin: float = 0.25
    # Keeping a check off the coder's provider is worth some room, not the last
    # of it: a provider with less room than this (1.0 = on pace to last until
    # its windows reset) is not used just to be a different one.
    cross_min_room: float = 0.5
    adaptive: Literal["off", "observe", "auto"] = "observe"
    adaptive_min_tasks: int = 5


@dataclass(frozen=True)
class Local:
    """Claude Code pointed at Ollama on the PC, through the Mac's tunnel."""

    base_url: str = "http://127.0.0.1:11436"
    model: str = "qwen3.8:27b"
    max_context_tokens: int = 65536
    config_dir: str = "~/.claude-local"
    connect_command: str = ""
    fallback: Literal["cloud", "wait"] = "cloud"
    timeout: str = "3h"


@dataclass(frozen=True)
class EngineSettings:
    bin: str = ""
    sandbox: Literal["on", "off"] = "on"
    # Claude Code only: start a session with just the tools its role needs and
    # no skill listing. Measured 2026-11-29: the fixed prompt of a session falls
    # from about 22,000 tokens to about 7,600 (coder) or 1,700 (judge).
    lean: bool = True


@dataclass(frozen=True)
class Engines:
    freehand: EngineSettings = field(default_factory=lambda: EngineSettings(bin="uvx"))
    claude: EngineSettings = field(default_factory=lambda: EngineSettings(bin="claude"))
    fw: EngineSettings = field(default_factory=lambda: EngineSettings(bin="fw"))
    codex: EngineSettings = field(default_factory=lambda: EngineSettings(bin="codex"))
    agy: EngineSettings = field(default_factory=lambda: EngineSettings(bin="agy"))

    def get(self, engine: str) -> EngineSettings:
        key = "claude" if engine.startswith("claude") else engine
        return typing.cast(EngineSettings, getattr(self, key))


@dataclass(frozen=True)
class Sandbox:
    allowed_domains: list[str] = field(default_factory=list)
    extra_write: list[str] = field(default_factory=list)
    env_pass: list[str] = field(default_factory=list)
    # Claude Code sessions get none of your MCP servers or claude.ai connectors
    # (Google Drive and the like) unless this is true: the sandbox confines the
    # shell, not a connector.
    mcp: bool = False


@dataclass(frozen=True)
class Telegram:
    enabled: bool = True
    token_env: str = "TELEGRAM_BOT_TOKEN"
    chat_id_env: str = "TELEGRAM_CHAT_ID"
    user_id_env: str = "TELEGRAM_USER_ID"
    api_url: str = "https://api.telegram.org"


@dataclass(frozen=True)
class Paths:
    herdr_usage: str = "~/.cache/herdr-usage/claude.json"
    codex_sessions: str = "~/.codex/sessions"
    prices: str = ""  # default: the prices.json shipped with forge
    logs: str = ""  # where session logs go (default: .forge/logs in the project)


@dataclass(frozen=True)
class Dispatch:
    poll: str = "2m"
    wake_check: str = "2s"


@dataclass(frozen=True)
class FirstTests:
    """Proof that the tests came first: a bead's new tests must fail on the
    base commit (and pass on the branch, which the gate shows)."""

    first: Literal["off", "warn", "require"] = "warn"
    # The tiers whose beads get their tests written first, by a tester session
    # on another provider than the coder's when one has room. The coder then
    # makes those tests pass and may not change them. [] turns it off.
    tester: list[str] = field(default_factory=lambda: ["standard", "hard"])
    patterns: list[str] = field(
        default_factory=lambda: ["test_*.py", "*_test.py", "tests/*", "test/*"]
    )
    command: str = "uv run pytest -q {files}"
    timeout: str = "10m"


@dataclass(frozen=True)
class Mutation:
    """Mutation testing after review, for the tiers listed."""

    enabled: bool = False
    tiers: list[str] = field(default_factory=lambda: ["hard"])
    command: str = "uv run mutmut run --paths-to-mutate {files}"
    results: str = "uv run mutmut results"
    timeout: str = "30m"
    max_findings: int = 10


@dataclass(frozen=True)
class Spec:
    """What a bead needs before forge starts it."""

    check: Literal["off", "warn", "require"] = "require"


@dataclass(frozen=True)
class Flaky:
    rerun: bool = True  # run a failing gate once more before believing it


@dataclass(frozen=True)
class Spend:
    """Budgets in US dollars (estimates). 0 means no cap. The ledger is shared
    by every forge project on this machine."""

    per_bead_usd: float = 0.0
    per_day_usd: float = 0.0
    claude_day_usd: float = 0.0
    codex_day_usd: float = 0.0
    agy_day_usd: float = 0.0
    fw_day_usd: float = 0.0
    warn_at: float = 0.8
    ledger: str = "~/.local/state/forge/spend.jsonl"
    heavy_waits_when_nearly_full: bool = True


@dataclass(frozen=True)
class Quiet:
    """Quiet hours, as "23:00-07:00" in local time. Messages are sent without
    sound; with ``pause_sessions`` no new session starts either."""

    hours: str = ""
    pause_sessions: bool = False


@dataclass(frozen=True)
class Secrets:
    scan: bool = True  # scan the diff before a handoff, a push and a merge
    allow: list[str] = field(default_factory=list)  # path globs that are not scanned


@dataclass(frozen=True)
class ContextPack:
    pack: bool = True  # list the files a bead probably touches in the brief
    max_files: int = 12


@dataclass(frozen=True)
class Lessons:
    max_in_prompt: int = 20


@dataclass(frozen=True)
class Notices:
    """Where the notices that need you are shown, besides Telegram."""

    desktop: bool = True  # a macOS notification from `forge run`


@dataclass(frozen=True)
class Lead:
    """The lead: a session that answers what would otherwise wait for the human.

    When a bead stops (an agent asks, a review is stuck, sessions failed) or a
    follow-up is filed, forge starts a lead session with the question, the bead
    and the project's plan. It answers what the plan settles and passes on what
    is the person's to decide. Everything it decides is listed by
    ``forge decisions`` and can be reversed with ``forge decide``.
    """

    enabled: bool = True
    # After this many decisions on one bead the next stop goes to the human:
    # a bead that keeps stopping needs a person.
    max_per_bead: int = 4
    follow_ups: bool = True
    # May it allow a bead more money once, when it stops on its budget?
    may_raise_budget: bool = True
    # Where the plan and the intent are written down, for the lead to read first.
    read_first: list[str] = field(default_factory=lambda: ["README.md", "docs"])


@dataclass(frozen=True)
class Config:
    project: Project = field(default_factory=Project)
    agents: Agents = field(default_factory=Agents)
    ship: Ship = field(default_factory=Ship)
    slots: Slots = field(default_factory=Slots)
    worktrees: Worktrees = field(default_factory=Worktrees)
    session: Session = field(default_factory=Session)
    budget: Budgets = field(default_factory=Budgets)
    review: Review = field(default_factory=Review)
    routing: Routing = field(default_factory=Routing)
    rate_limits: RateLimits = field(default_factory=RateLimits)
    local: Local = field(default_factory=Local)
    engines: Engines = field(default_factory=Engines)
    sandbox: Sandbox = field(default_factory=Sandbox)
    tools: Tools = field(default_factory=Tools)
    schedule: Schedule = field(default_factory=Schedule)
    lead: Lead = field(default_factory=Lead)
    notices: Notices = field(default_factory=Notices)
    telegram: Telegram = field(default_factory=Telegram)
    paths: Paths = field(default_factory=Paths)
    dispatch: Dispatch = field(default_factory=Dispatch)
    tests: FirstTests = field(default_factory=FirstTests)
    mutation: Mutation = field(default_factory=Mutation)
    spec: Spec = field(default_factory=Spec)
    flaky: Flaky = field(default_factory=Flaky)
    spend: Spend = field(default_factory=Spend)
    quiet: Quiet = field(default_factory=Quiet)
    secrets: Secrets = field(default_factory=Secrets)
    context: ContextPack = field(default_factory=ContextPack)
    lessons: Lessons = field(default_factory=Lessons)
    # Set by load(): the primary checkout, where forge.toml lives.
    primary: Path = field(default_factory=Path.cwd)

    # ---- derived paths -------------------------------------------------
    @property
    def forge_dir(self) -> Path:
        return self.primary / ".forge"

    @property
    def state_dir(self) -> Path:
        return self.forge_dir / "state"

    @property
    def logs_dir(self) -> Path:
        if self.paths.logs:
            return _resolve(self.paths.logs, self.primary)
        return self.forge_dir / "logs"

    @property
    def precedents_path(self) -> Path:
        return self.forge_dir / "precedents.md"

    @property
    def worktree_root(self) -> Path:
        if self.worktrees.dir:
            return _resolve(self.worktrees.dir, self.primary)
        return self.primary.parent / f"{self.primary.name}-forge"

    def coder_worktrees(self, *, expanded: bool = False) -> list[Path]:
        count = self.slots.coder_limit if expanded else self.slots.coder
        paths = [_resolve(p, self.primary) for p in self.worktrees.coder]
        paths.extend(self.worktree_root / f"coder-{i}" for i in range(len(paths) + 1, count + 1))
        return paths

    def reviewer_worktree(self) -> Path:
        if self.worktrees.reviewer:
            return _resolve(self.worktrees.reviewer, self.primary)
        return self.worktree_root / "review"

    def reviewer_slots(self, *, expanded: bool = False) -> list[str]:
        count = self.slots.reviewer_limit if expanded else self.slots.reviewer
        return ["review", *(f"review-{i}" for i in range(2, count + 1))]

    def reviewer_worktrees(self, *, expanded: bool = False) -> list[Path]:
        """Keep the original detached checkout and put extra slots beside it."""
        first = self.reviewer_worktree()
        count = self.slots.reviewer_limit if expanded else self.slots.reviewer
        return [first, *(first.with_name(f"{first.name}-{i}") for i in range(2, count + 1))]

    def all_worktrees(self, *, expanded: bool = False) -> list[Path]:
        return [
            *self.coder_worktrees(expanded=expanded),
            *self.reviewer_worktrees(expanded=expanded),
            self.merge_worktree(),
        ]

    def merge_worktree(self) -> Path:
        if self.worktrees.merge:
            return _resolve(self.worktrees.merge, self.primary)
        return self.worktree_root / "merge"

    def agent_name(self, role: str) -> str:
        """The bd assignee for a role. The classifier acts as the planner."""
        if role == "human":
            return self.project.human
        if role == "classifier":
            role = "planner"
        return typing.cast(str, getattr(self.agents, role))

    def role_of(self, assignee: str) -> str | None:
        """The role an assignee name plays, or None for an unknown name."""
        if assignee and assignee == self.project.human:
            return "human"
        for role in ("coder", "reviewer", "judge", "planner"):
            if assignee and assignee == getattr(self.agents, role):
                return role
        return None

    def session_timeout(self, engine: str) -> int:
        text = self.local.timeout if engine == "claude-local" else self.session.timeout
        return parse_duration(text)


def _resolve(text: str, base: Path) -> Path:
    path = Path(os.path.expanduser(text))
    return path if path.is_absolute() else (base / path).resolve()


# ---- loading ----------------------------------------------------------


def _type_name(tp: Any) -> str:
    if get_origin(tp) is Literal:
        return "one of " + ", ".join(repr(a) for a in get_args(tp))
    if get_origin(tp) is list:
        return f"a list of {_type_name(get_args(tp)[0])}"
    return {str: "a string", int: "a whole number", float: "a number", bool: "true or false"}.get(
        tp, getattr(tp, "__name__", str(tp))
    )


def _convert(tp: Any, value: Any, path: str, errors: list[str], default: Any = None) -> Any:
    """``value`` as type ``tp``, or the sentinel ``_BAD`` after recording an error.

    ``default`` is the value the key has when the file does not set it; a table
    is merged over it, so setting one key of a route keeps the others.
    """
    if dataclasses.is_dataclass(tp) and isinstance(tp, type):
        if not isinstance(value, dict):
            errors.append(f"{path}: expected a table")
            return _BAD
        return _build(tp, value, path, errors, default)
    origin = get_origin(tp)
    if origin is Literal:
        if value not in get_args(tp):
            errors.append(f"{path}: must be {_type_name(tp)} (got {value!r})")
            return _BAD
        return value
    if origin is list:
        if not isinstance(value, list):
            errors.append(f"{path}: expected {_type_name(tp)}")
            return _BAD
        item_type = get_args(tp)[0]
        items = [_convert(item_type, v, f"{path}[{i}]", errors) for i, v in enumerate(value)]
        return _BAD if any(i is _BAD for i in items) else items
    if tp is bool:
        if not isinstance(value, bool):
            errors.append(f"{path}: expected true or false (got {value!r})")
            return _BAD
        return value
    if tp is int:
        if isinstance(value, bool) or not isinstance(value, int):
            errors.append(f"{path}: expected a whole number (got {value!r})")
            return _BAD
        return value
    if tp is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            errors.append(f"{path}: expected a number (got {value!r})")
            return _BAD
        return float(value)
    if tp is str:
        if not isinstance(value, str):
            errors.append(f"{path}: expected a string (got {value!r})")
            return _BAD
        return value
    raise TypeError(f"unsupported schema type at {path}: {tp!r}")


_BAD: Any = object()


def _build(cls: type, data: dict[str, Any], path: str, errors: list[str], base: Any = None) -> Any:
    """An instance of ``cls`` from ``data``, laid over ``base`` (default: ``cls()``)."""
    hints = typing.get_type_hints(cls)
    known = {f.name for f in dataclasses.fields(cls) if f.name != "primary"}
    if base is None:
        base = cls()
    kwargs: dict[str, Any] = {}
    for key, value in data.items():
        where = f"{path}.{key}" if path else key
        if key not in known:
            hint = _closest(key, known)
            errors.append(f"{where}: unknown key" + (f" (did you mean {hint}?)" if hint else ""))
            continue
        converted = _convert(hints[key], value, where, errors, getattr(base, key))
        if converted is not _BAD:
            kwargs[key] = converted
    if cls is Route and kwargs.get("engine", base.engine) != base.engine and "model" not in data:
        # A model belongs to its engine: changing only the engine must not
        # carry the default route's model over to it.
        kwargs["model"] = ""
    return dataclasses.replace(base, **kwargs)


def _closest(key: str, known: set[str]) -> str | None:
    import difflib

    match = difflib.get_close_matches(key, sorted(known), n=1)
    return match[0] if match else None


_DURATION_KEYS = (
    ("project", "gate_timeout"),
    ("session", "timeout"),
    ("session", "kill_grace"),
    ("local", "timeout"),
    ("dispatch", "poll"),
    ("dispatch", "wake_check"),
    ("tests", "timeout"),
    ("mutation", "timeout"),
    ("review", "repro_timeout"),
)
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")
QUIET_HOURS = re.compile(r"^([01]?\d|2[0-3]):[0-5]\d-([01]?\d|2[0-3]):[0-5]\d$")
_PREFIX = re.compile(r"^[a-z][a-z0-9]{1,11}$")


def _check(cfg: Config, errors: list[str]) -> None:
    """Rules that span more than one key."""
    p = cfg.project
    if not p.bead_prefix:
        errors.append("project.bead_prefix: required (the prefix of this project's bead ids)")
    elif not _PREFIX.match(p.bead_prefix):
        errors.append(
            f"project.bead_prefix: must be 2-12 lowercase letters or digits, starting with a "
            f"letter (got {p.bead_prefix!r})"
        )
    if not p.human:
        errors.append("project.human: required (your bd assignee name)")
    if not p.gate.strip():
        errors.append("project.gate: required (the command that must pass before a handoff)")
    names = {
        "agents.coder": cfg.agents.coder,
        "agents.reviewer": cfg.agents.reviewer,
        "agents.judge": cfg.agents.judge,
        "agents.planner": cfg.agents.planner,
    }
    for key, name in names.items():
        if not _NAME.match(name):
            errors.append(f"{key}: must be a name without spaces (got {name!r})")
    all_names = [*names.values(), p.human]
    if len(set(all_names)) != len(all_names):
        errors.append("agents: every agent name and project.human must be different")
    if cfg.ship.mode == "pr" and not cfg.ship.github_account:
        errors.append("ship.github_account: required in pr mode (the account the agents act as)")
    if not p.base.strip():
        errors.append("project.base: required (the branch work starts from and merges into)")
    if not 1 <= cfg.slots.coder <= 16:
        errors.append("slots.coder: must be at least 1 and at most 16")
    if not 1 <= cfg.slots.reviewer <= 16:
        errors.append("slots.reviewer: must be at least 1 and at most 16")
    for key, minimum in (("max_coders", cfg.slots.coder), ("max_reviewers", cfg.slots.reviewer)):
        low = minimum if cfg.slots.dynamic else 1
        if not low <= getattr(cfg.slots, key) <= 16:
            errors.append(f"slots.{key}: must be at least {low} and at most 16")
    if cfg.session.max_failures < 1:
        errors.append("session.max_failures: must be at least 1")
    if cfg.local.max_context_tokens < 1024:
        errors.append("local.max_context_tokens: must be at least 1024")
    if not cfg.local.base_url.startswith(("http://", "https://")):
        errors.append(
            f"local.base_url: must start with http:// or https:// (got {cfg.local.base_url!r})"
        )
    if not cfg.telegram.api_url.startswith(("http://", "https://")):
        errors.append("telegram.api_url: must start with http:// or https://")
    # Match Git's resolved worktree identity before any detached checkout or clean.
    trees: list[Path] = []
    if not cfg.reviewer_worktree().name:
        errors.append("worktrees.reviewer: a filesystem root cannot be a checkout")
    elif max(cfg.slots.coder_limit, cfg.slots.reviewer_limit) <= 16:
        trees = [path.resolve() for path in cfg.all_worktrees(expanded=True)]
    if len(set(trees)) != len(trees):
        errors.append("worktrees: every worktree needs its own directory")
    if cfg.primary.resolve() in trees:
        errors.append("worktrees: a worktree cannot be the primary checkout itself")
    if cfg.worktrees.coder and len(cfg.worktrees.coder) != cfg.slots.coder:
        errors.append(
            f"worktrees.coder: lists {len(cfg.worktrees.coder)} paths but slots.coder is "
            f"{cfg.slots.coder}"
        )
    for section, key in _DURATION_KEYS:
        text = getattr(getattr(cfg, section), key)
        try:
            seconds = parse_duration(text)
        except ValueError as exc:
            errors.append(f"{section}.{key}: {exc}")
            continue
        if seconds == 0 and section == "dispatch":
            errors.append(f"{section}.{key}: must be more than 0")
    if cfg.quiet.hours and not QUIET_HOURS.match(cfg.quiet.hours):
        errors.append(f'quiet.hours: expected a range like "23:00-07:00" (got {cfg.quiet.hours!r})')
    for tier in cfg.mutation.tiers:
        if tier not in TIERS:
            errors.append(f"mutation.tiers: {tier!r} is not a tier ({', '.join(TIERS)})")
    spend = cfg.spend
    for key in (
        "per_bead_usd",
        "per_day_usd",
        "claude_day_usd",
        "codex_day_usd",
        "agy_day_usd",
        "fw_day_usd",
    ):
        if getattr(spend, key) < 0:
            errors.append(f"spend.{key}: cannot be negative")
    if not 0 < spend.warn_at <= 1:
        errors.append(f"spend.warn_at: must be above 0 and at most 1 (got {spend.warn_at})")
    if "{files}" not in cfg.tests.command and cfg.tests.first != "off":
        errors.append("tests.command: must contain {files}, where the test files are put")
    if cfg.review.max_rounds < 1:
        errors.append("review.max_rounds: must be at least 1")
    for key in ("five_hour_threshold", "weekly_threshold"):
        value = getattr(cfg.rate_limits, key)
        if not 0 < value <= 1:
            errors.append(f"rate_limits.{key}: must be above 0 and at most 1 (got {value})")
    for role in ROLES:
        budget = cfg.budget.role(role)
        if budget.max_turns < 0 or budget.max_usd < 0:
            errors.append(f"budget.{role}: max_turns and max_usd cannot be negative")
    if not 2 <= cfg.schedule.adaptive_min_tasks <= 30:
        errors.append("schedule.adaptive_min_tasks: use 2 to 30 distinct tasks")
    for tier in TIERS:
        group = cfg.routing.tier(tier)
        if not group.coder_candidates:
            continue
        seen = set()
        for route in (group.coder, *group.coder_candidates):
            where = f"routing.{tier}.coder_candidates"
            if not route.model.strip():
                errors.append(f"{where}: specify the model on the coder and all alternatives")
            if route.engine == "claude-local":
                errors.append(f"{where}: automatic selection is not available for local routes")
            candidate_key = (route.engine, route.model, route.effort)
            if candidate_key in seen:
                errors.append(f"{where}: duplicate route {route.label()}")
            seen.add(candidate_key)
    for where, route in _all_routes(cfg):
        if route.engine == "freehand" and not where.split("[")[0].endswith(".coder"):
            errors.append(f"{where}: freehand only supports the coder role")
        if route.engine == "fw" and not route.model:
            errors.append(
                f"{where}.model: the fw engine needs a model, for example deepseek-flash-latest[1m]"
            )
    if cfg.rate_limits.on_limit == "fallback" and not any(
        cfg.rate_limits.fallback.role(r) for r in ROLES
    ):
        errors.append(
            "rate_limits.on_limit: 'fallback' needs at least one rate_limits.fallback list"
        )


def _all_routes(cfg: Config) -> list[tuple[str, Route]]:
    """Every route in the configuration, with its key path."""
    routes: list[tuple[str, Route]] = []
    for tier in TIERS:
        tiered = cfg.routing.tier(tier)
        routes.append((f"routing.{tier}.coder", tiered.coder))
        routes.append((f"routing.{tier}.reviewer", tiered.reviewer))
    for role in ("judge", "planner", "classifier", "integration", "tester", "lead"):
        routes.append((f"routing.{role}", getattr(cfg.routing, role)))
    for role in ROLES:
        for index, route in enumerate(cfg.rate_limits.fallback.role(role)):
            routes.append((f"rate_limits.fallback.{role}[{index}]", route))
    return routes


def from_dict(data: dict[str, Any], primary: Path) -> Config:
    """Build and validate a Config from parsed TOML."""
    errors: list[str] = []
    cfg: Config = _build(Config, data, "", errors)
    cfg = dataclasses.replace(cfg, primary=primary)
    if not cfg.project.name:
        cfg = dataclasses.replace(cfg, project=dataclasses.replace(cfg.project, name=primary.name))
    _check(cfg, errors)
    if errors:
        raise ConfigError(errors)
    return cfg


def load(path: Path) -> Config:
    """Read and validate ``path``. The primary checkout is its directory."""
    path = path.resolve()
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except FileNotFoundError:
        raise ConfigError(["not found. Run `forge init` in the project first."], path) from None
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError([f"not valid TOML: {exc}"], path) from None
    try:
        return from_dict(data, path.parent)
    except ConfigError as exc:
        raise ConfigError(exc.errors, path) from None


def find(start: Path | None = None, *, use_env: bool = True) -> Path:
    """The forge.toml that applies to ``start``.

    ``FORGE_PROJECT`` (set for every session forge starts) wins, unless the
    caller named the folder itself (``--project``, ``use_env=False``). Then the main
    checkout of the git repository ``start`` is in: forge.toml is committed, so
    every worktree holds a copy, and a command typed inside a worktree must
    still mean the one project (one state folder, one lock), not a second one
    rooted at the worktree. Otherwise the file is searched upward from
    ``start``.
    """
    env = os.environ.get("FORGE_PROJECT") if use_env else None
    if env:
        return Path(env) / CONFIG_NAME
    here = (start or Path.cwd()).resolve()
    main = _main_checkout(here)
    if main and (main / CONFIG_NAME).is_file():
        return main / CONFIG_NAME
    for folder in (here, *here.parents):
        if (folder / CONFIG_NAME).is_file():
            return folder / CONFIG_NAME
    raise ConfigError([f"no {CONFIG_NAME} found in {here} or above it. Run `forge init` first."])


def _main_checkout(here: Path) -> Path | None:
    import subprocess

    try:
        out = subprocess.run(
            ["git", "-C", str(here), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    common = Path(out)
    return common.parent if common.name == ".git" else None


def render_facts(cfg: Config) -> str:
    """The short project facts that every prompt ends with."""
    p = cfg.project
    lines = [
        "# Project facts",
        f"- Project: {p.name} (bead prefix `{p.bead_prefix}`), base branch `{p.base}`.",
        f"- People: {cfg.agents.coder} codes, {cfg.agents.reviewer} reviews, "
        f"{p.human} is the human who decides and approves.",
        f"- Gate (must pass before a handoff): `{p.gate}`",
    ]
    if cfg.ship.mode == "pr":
        lines.append(
            "- Ship mode: pull requests. forge pushes the branch and opens the pull request; "
            f"{p.human} merges it. Do not push or use `gh` yourself."
        )
    else:
        lines.append(
            "- Ship mode: local. forge merges passed work into "
            f"`{p.base}` itself. Do not merge or push."
        )
    if p.facts.strip():
        lines.append("")
        lines.append(p.facts.strip())
    return "\n".join(lines) + "\n"


def default_toml(
    *,
    name: str,
    prefix: str,
    human: str,
    mode: str = "pr",
    github_account: str = "",
    gate: str = "uv run ruff check && uv run pytest -q",
    coder: str = "Ralph",
    reviewer: str = "Alice",
    slots: int = 2,
) -> str:
    """The forge.toml that `forge init` writes: the required keys, and the
    common optional ones as comments."""
    account = f'github_account = "{github_account}"\n' if mode == "pr" else ""
    return f"""# forge configuration for {name}. Check it with `forge config check`.

[project]
name = "{name}"
bead_prefix = "{prefix}"
base = "main"
human = "{human}"
gate = "{gate}"
# Short facts every session should know: paths, stack, services, review traps.
facts = \"\"\"
\"\"\"

[agents]
coder = "{coder}"
reviewer = "{reviewer}"

[ship]
mode = "{mode}"
{account}
[slots]
coder = {slots}
# reviewer = 1  # Detached checkouts shared by review and judge jobs.
# dynamic = true  # Start extra workers only when independent tasks are ready.
# max_coders = 8
# max_reviewers = 4

# Routing by difficulty. Uncomment to change a default.
# [routing.trivial.coder]
# engine = "claude-local"
# [routing.standard.coder]
# engine = "claude"
# model = "claude-sonnet-5-5"
# effort = "medium"
# [routing.hard.reviewer]
# engine = "codex"
# effort = "high"
# mode = "full"

# What to do at a usage limit: "wait" for the reset, or "fallback".
# [rate_limits]
# on_limit = "fallback"
# [[rate_limits.fallback.coder]]
# engine = "codex"

# The local model (Claude Code on the PC's Ollama, through the tunnel).
# [local]
# base_url = "http://127.0.0.1:11436"
# model = "qwen3.8:27b"
# connect_command = ""
"""
