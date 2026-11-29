"""``forge layout``: the Herdr space, tab and panes that run a project.

The target is one space named after the project with a tab ``forge`` and three
named panes: ``forge run``, ``forge watch`` and ``forge queue --watch``. The
names (``forge-run:<project>`` and so on) are how a second run finds them.

``plan`` is pure: configuration and the current layout in, steps out. ``apply``
runs the steps through an injected runner, so tests never need a window.
Everything here rests on what ``herdr-app commands`` documents; see the notes
in ``plan`` for what it does not say.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from forge.api import Result
from forge.config import Config

TAB_NAME = "forge"
PANES = ("run", "watch", "queue")
# ``herdr-app ls`` does not document how an ended terminal looks. These are the
# statuses treated as ended; anything else counts as alive (the conservative
# choice: a live-looking pane is never replaced).
ENDED = frozenset({"exited", "dead", "ended", "stopped", "closed"})

Runner = Callable[[str, dict[str, Any]], dict[str, Any]]


class HerdrError(Exception):
    """``herdr-app`` is missing, or refused a command."""


@dataclass(frozen=True)
class Pane:
    pane: str
    terminal: str = ""
    name: str = ""
    status: str = ""

    @property
    def ended(self) -> bool:
        return self.status.lower() in ENDED


@dataclass(frozen=True)
class Tab:
    id: str
    name: str
    panes: tuple[Pane, ...] = ()


@dataclass(frozen=True)
class Space:
    id: str
    name: str
    tabs: tuple[Tab, ...] = ()


@dataclass(frozen=True)
class Step:
    """One ``herdr-app do`` call. A value ``"@name"`` in ``args`` is the pane id
    that an earlier step saved under ``name`` from its reply."""

    command: str
    args: dict[str, Any]
    why: str
    save: str = ""

    def describe(self) -> str:
        return f"herdr-app do {self.command} {json.dumps(self.args)}  # {self.why}"


@dataclass
class Outcome:
    step: Step
    ok: bool
    reply: dict[str, Any] = field(default_factory=dict)
    error: str = ""

    def to_json(self) -> dict[str, Any]:
        return {
            "command": self.step.command,
            "args": self.step.args,
            "why": self.step.why,
            "ok": self.ok,
            "reply": self.reply,
            "error": self.error,
        }


# ---- reading the current layout ----------------------------------------


def parse_ls(data: Any) -> list[Space]:
    """The spaces in ``herdr-app ls`` JSON. Unknown or missing fields are skipped."""
    spaces: list[Space] = []
    rows = data.get("spaces", []) if isinstance(data, dict) else []
    for s in rows:
        tabs = []
        for t in s.get("tabs", []) or []:
            panes = tuple(
                Pane(
                    pane=str(term.get("pane") or ""),
                    terminal=str(term.get("terminal") or ""),
                    name=str(term.get("name") or ""),
                    status=str(term.get("status") or ""),
                )
                for term in t.get("terminals", []) or []
                if term.get("pane")
            )
            tabs.append(Tab(str(t.get("id", "")), str(t.get("name") or ""), panes))
        spaces.append(Space(str(s.get("id", "")), str(s.get("name") or ""), tuple(tabs)))
    return spaces


def pane_name(kind: str, project: str) -> str:
    return f"forge-{kind}:{project}"


def pane_argv(cfg: Config, kind: str) -> list[str]:
    """The program a pane runs. ``--project`` makes it independent of the
    pane's working directory; ``direnv exec`` loads ``.envrc`` (TELEGRAM_*)
    only when the file exists."""
    primary = str(cfg.primary)
    sub = {
        "run": ["forge", "run"],
        "watch": ["forge", "watch"],
        "queue": ["forge", "queue", "--watch"],
    }[kind]
    argv = [*sub, "--project", primary]
    if (cfg.primary / ".envrc").is_file():
        argv = ["direnv", "exec", primary, *argv]
    return argv


# ---- planning -----------------------------------------------------------


def plan(
    cfg: Config, existing: list[Space], *, space: str = "", restart: bool = False
) -> list[Step]:
    """The steps that bring the desktop to the target layout, possibly none."""
    return plan_with_notes(cfg, existing, space=space, restart=restart)[0]


def plan_with_notes(
    cfg: Config, existing: list[Space], *, space: str = "", restart: bool = False
) -> tuple[list[Step], list[str]]:
    """Like ``plan``, plus plain-language notes (panes left alone and why).

    Not documented by ``herdr-app commands``, so assumed: a pane's name shows
    as the terminal ``name`` in ``herdr-app ls`` after ``pane.rename``; a split
    starts in the folder of the pane it splits (``pane.split`` has no folder
    argument; the commands also carry ``--project``); a creating command's
    reply holds the new ``pane`` id.
    """
    project = cfg.project.name
    space_name = space or project
    folder = str(cfg.primary)
    found = next((s for s in existing if s.name == space_name), None)
    tab = next((t for t in found.tabs if t.name == TAB_NAME), None) if found else None
    named: dict[str, Pane] = {}
    in_tab: set[str] = set()
    if found:
        for t in found.tabs:
            for p in t.panes:
                named.setdefault(p.name, p)
                if t is tab:
                    in_tab.add(p.name)

    steps: list[Step] = []
    notes: list[str] = []
    anchor: str | None = tab.panes[0].pane if tab and tab.panes else None
    refs: dict[str, str] = {}  # kind -> pane id or "@ref" of a pane in the forge tab
    direction = {"run": "right", "watch": "right", "queue": "down"}

    for kind in PANES:
        name = pane_name(kind, project)
        argv = pane_argv(cfg, kind)
        have = named.get(name)
        if have and not have.ended:
            if name in in_tab:
                refs[kind] = have.pane
                anchor = anchor or have.pane
            notes.append(f"{name}: already running, left alone")
            continue
        if have and have.ended and not restart:
            notes.append(f"{name}: its process has exited; run again with --restart")
            if name in in_tab:
                refs[kind] = have.pane
                anchor = anchor or have.pane
            continue
        ref = f"@{kind}"
        if have and have.ended:
            # --restart: start the new pane beside the old one, then close the old.
            steps.append(
                Step(
                    "pane.split",
                    {"direction": direction[kind], "pane": have.pane, "argv": argv},
                    f"restart {name}",
                    save=kind,
                )
            )
            steps.append(Step("pane.close", {"pane": have.pane}, f"close the ended {name}"))
            steps.append(Step("pane.rename", {"pane": ref, "name": name}, f"name the pane {name}"))
            refs[kind] = ref
            anchor = anchor or ref
            continue
        if anchor is None:
            if found is None:
                steps.append(
                    Step(
                        "space.new",
                        {
                            "name": space_name,
                            "folder": folder,
                            "tab": TAB_NAME,
                            "argv": argv,
                            "focus": False,
                        },
                        f"make the space {space_name} with its {TAB_NAME} tab and {name}",
                        save=kind,
                    )
                )
                found = Space("@new", space_name)  # later missing panes split, never re-create
            else:
                steps.append(
                    Step(
                        "tab.new",
                        {
                            "name": TAB_NAME,
                            "space": found.id,
                            "folder": folder,
                            "argv": argv,
                            "focus": False,
                        },
                        f"make the {TAB_NAME} tab in {space_name} with {name}",
                        save=kind,
                    )
                )
            anchor = ref
        else:
            near = refs.get("watch") if kind == "queue" else None
            steps.append(
                Step(
                    "pane.split",
                    {"direction": direction[kind], "pane": near or anchor, "argv": argv},
                    f"start {name}",
                    save=kind,
                )
            )
        steps.append(Step("pane.rename", {"pane": ref, "name": name}, f"name the pane {name}"))
        refs[kind] = ref
    return steps, notes


# ---- running the steps --------------------------------------------------


def _resolve(args: dict[str, Any], saved: dict[str, str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in args.items():
        if isinstance(value, str) and value.startswith("@") and value[1:] in saved:
            value = saved[value[1:]]
        out[key] = value
    return out


def apply(steps: list[Step], run: Runner) -> Result:
    """Run the steps in order and stop at the first that fails."""
    saved: dict[str, str] = {}
    outcomes: list[Outcome] = []
    for step in steps:
        args = _resolve(step.args, saved)
        try:
            reply = run(step.command, args)
            if step.save:
                pane = reply.get("pane")
                if not isinstance(pane, str) or not pane:
                    raise HerdrError(f"{step.command} did not return a pane id: {reply}")
                saved[step.save] = pane
        except HerdrError as exc:
            outcomes.append(Outcome(Step(step.command, args, step.why), False, error=str(exc)))
            data = {"steps": [o.to_json() for o in outcomes]}
            return Result.fail(
                f"Stopped at `{step.command}` ({step.why}): {exc}\n"
                "Run `forge layout` again: what exists is reused.",
                1,
                **data,
            )
        outcomes.append(Outcome(Step(step.command, args, step.why), True, reply))
    return Result(
        True,
        f"Done: {len(outcomes)} step(s).",
        data={"steps": [o.to_json() for o in outcomes]},
    )


# ---- the real herdr-app -------------------------------------------------


def herdr_bin() -> str:
    path = shutil.which("herdr-app")
    if not path:
        raise HerdrError("herdr-app is not installed or not on PATH; forge layout needs it.")
    return path


def _call(argv: list[str]) -> Any:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    except OSError as exc:
        raise HerdrError(f"cannot run herdr-app: {exc}") from None
    out = proc.stdout.strip()
    try:
        data = json.loads(out) if out else {}
    except json.JSONDecodeError:
        data = None
    if isinstance(data, dict) and data.get("error"):
        raise HerdrError(str(data["error"]))
    if proc.returncode != 0:
        raise HerdrError((proc.stderr or out or f"exit {proc.returncode}").strip())
    if data is None:
        raise HerdrError(f"herdr-app printed something that is not JSON: {out[:200]!r}")
    return data


def read_layout() -> list[Space]:
    return parse_ls(_call([herdr_bin(), "ls"]))


def runner() -> Runner:
    binary = herdr_bin()

    def run(command: str, args: dict[str, Any]) -> dict[str, Any]:
        data = _call([binary, "do", command, json.dumps(args)])
        return data if isinstance(data, dict) else {}

    return run


def layout(
    cfg: Config,
    *,
    dry_run: bool = False,
    restart: bool = False,
    space: str = "",
    ls: Callable[[], list[Space]] | None = None,
    run: Runner | None = None,
) -> Result:
    """Plan, and unless ``dry_run`` apply, the layout for ``cfg``."""
    try:
        current = (ls or read_layout)()
    except HerdrError as exc:
        return Result.fail(str(exc), 1)
    steps, notes = plan_with_notes(cfg, current, space=space, restart=restart)
    data: dict[str, Any] = {
        "space": space or cfg.project.name,
        "dry_run": dry_run,
        "notes": notes,
        "planned": [s.describe() for s in steps],
    }
    note_text = "".join(f"\n  {n}" for n in notes)
    if not steps:
        return Result(
            True, "Nothing to do: the layout is complete." + note_text, data=data | {"steps": []}
        )
    if dry_run:
        lines = "\n".join(f"  {s.describe()}" for s in steps)
        return Result(
            True,
            f"Would run {len(steps)} step(s) (nothing was run):\n{lines}{note_text}",
            data=data | {"steps": []},
        )
    try:
        result = apply(steps, run or runner())
    except HerdrError as exc:
        return Result.fail(str(exc), 1, **data)
    result.data = data | result.data
    result.message += note_text
    return result
