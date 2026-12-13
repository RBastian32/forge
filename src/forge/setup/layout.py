"""``forge layout``: the Herdr space, tab and panes that run a project.

The target is one space named after the project with three tabs, so that each
view has room:

* ``status``: the project's board (``forge board --watch``) on the left; on the
  right the lead's decisions (``forge decisions --watch``) and, under them, the
  lead's own seat and the judge's (both are idle most of the time).
* ``agents``: one pane per working seat (``forge agent <seat> --watch``): the
  coders side by side, the reviewer and the tester under them.
* ``run``: ``forge run`` itself, the engine's own log.

The panes are named (``forge-board:<project>`` and so on); the names are how a
second run finds them.

``plan`` is pure: configuration and the current layout in, steps out. ``apply``
runs the steps through an injected runner, so tests never need a window.
What ``herdr-app commands`` does not say was read off the real Herdr on the
Mac (listing and saved layout only; nothing was created there):

* ``herdr-app ls`` does not show a pane's name. The name given by
  ``pane.rename`` is the ``title`` of the pane's block in Herdr's saved layout
  (``~/.local/state/herdr-core/default/docs.json``), keyed by the pane id.
* ``pane.split`` answers with the new ``pane``. ``space.new`` and ``tab.new``
  answer with the new ``terminal``; its pane is then looked up in the listing.

Both are how the restore-spaces script, which works against the real Herdr,
does it.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from forge.api import Result
from forge.config import Config

STATUS_TAB, AGENTS_TAB, RUN_TAB = "status", "agents", "run"
OLD_TAB = "forge"  # the single tab of the first layout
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


def docs_path() -> Path:
    """Herdr's saved layout; ``$FORGE_HERDR_DOCS`` names another file."""
    override = os.environ.get("FORGE_HERDR_DOCS")
    if override:
        return Path(override)
    return Path.home() / ".local" / "state" / "herdr-core" / "default" / "docs.json"


def parse_titles(doc: Any) -> dict[str, str]:
    """Pane id -> name, from every titled block anywhere in the saved layout."""
    titles: dict[str, str] = {}
    stack = [doc]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if node.get("type") == "block" and node.get("id") and node.get("title"):
                titles[str(node["id"])] = str(node["title"])
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return titles


def read_titles() -> dict[str, str]:
    try:
        return parse_titles(json.loads(docs_path().read_text()))
    except (OSError, ValueError):
        return {}


def with_titles(spaces: list[Space], titles: dict[str, str]) -> list[Space]:
    """The listing with each pane's name filled in from the saved layout."""
    if not titles:
        return spaces
    return [
        replace(
            s,
            tabs=tuple(
                replace(
                    t,
                    panes=tuple(replace(p, name=titles.get(p.pane, p.name)) for p in t.panes),
                )
                for t in s.tabs
            ),
        )
        for s in spaces
    ]


def pane_name(kind: str, project: str) -> str:
    return f"forge-{kind}:{project}"


def pane_argv(cfg: Config, kind: str) -> list[str]:
    """The program a pane runs. ``--project`` makes it independent of the
    pane's working directory; ``direnv exec`` loads ``.envrc`` (TELEGRAM_*)
    only when the file exists."""
    primary = str(cfg.primary)
    if kind.startswith("agent-"):
        sub = ["forge", "agent", kind.removeprefix("agent-"), "--watch"]
    else:
        sub = {
            "run": ["forge", "run"],
            "board": ["forge", "board", "--watch"],
            # What the lead decided for you, as it happens.
            "lead": ["forge", "decisions", "--watch"],
        }[kind]
    argv = [*sub, "--project", primary]
    if (cfg.primary / ".envrc").is_file():
        argv = ["direnv", "exec", primary, *argv]
    return argv


def tabs_of(cfg: Config) -> list[tuple[str, list[tuple[str, str, str]]]]:
    """The tabs and their panes: ``(tab, [(kind, beside which kind, direction)])``.
    The first pane of a tab opens it; each other one splits the pane named."""
    coders = [f"agent-coder-{i + 1}" for i in range(max(1, len(cfg.coder_worktrees())))]
    agents: list[tuple[str, str, str]] = [(coders[0], "", "")]
    agents += [(kind, before, "right") for before, kind in zip(coders, coders[1:], strict=False)]
    for index, slot in enumerate(cfg.reviewer_slots()):
        if index < max(1, len(coders) - 1):
            agents.append((f"agent-{slot}", coders[index], "down"))
        else:
            agents.append((f"agent-{slot}", agents[-1][0], "right"))
    if len(coders) > 1:
        agents.append(("agent-tester", coders[-1], "down"))
    else:
        agents.append(("agent-tester", "agent-review", "right"))
    # The lead is idle most of the time: its seat sits under its decisions.
    status = [
        ("board", "", ""),
        ("lead", "board", "right"),
        ("agent-lead", "lead", "down"),
        ("agent-judge", "agent-lead", "down"),
    ]
    return [(STATUS_TAB, status), (AGENTS_TAB, agents), (RUN_TAB, [("run", "", "")])]


def all_kinds(cfg: Config) -> list[str]:
    return [kind for _, panes in tabs_of(cfg) for kind, _, _ in panes]


# ---- planning -----------------------------------------------------------


def plan(
    cfg: Config, existing: list[Space], *, space: str = "", restart: bool = False
) -> list[Step]:
    """The steps that bring the desktop to the target layout, possibly none."""
    return plan_with_notes(cfg, existing, space=space, restart=restart)[0]


def plan_with_notes(
    cfg: Config,
    existing: list[Space],
    *,
    space: str = "",
    restart: bool = False,
    run_held: bool | None = None,
    views_only: bool = False,
) -> tuple[list[Step], list[str]]:
    """Like ``plan``, plus plain-language notes (panes left alone and why).

    ``existing`` must carry the pane names (``read_layout`` adds them from
    Herdr's saved layout). Still assumed, because nothing documents it: a split
    starts in the folder of the pane it splits (``pane.split`` has no folder
    argument; the commands also carry ``--project``), and how an ended terminal
    is listed (see ``ENDED``). For the pane that matters, ``forge run``, there
    is a signal that needs no Herdr: ``run_held`` says whether a ``forge run``
    holds the project's lock. A run pane without one is restarted by
    ``--restart`` and reported otherwise.
    """
    project = cfg.project.name
    space_name = space or project
    folder = str(cfg.primary)
    found = next((s for s in existing if s.name == space_name), None)
    named: dict[str, Pane] = {}
    if found:
        for t in found.tabs:
            for p in t.panes:
                named.setdefault(p.name, p)

    steps: list[Step] = []
    notes: list[str] = []
    for tab_name, panes in tabs_of(cfg):
        tab = next((t for t in found.tabs if t.name == tab_name), None) if found else None
        in_tab = {p.name for p in tab.panes} if tab else set()
        anchor: str | None = tab.panes[0].pane if tab and tab.panes else None
        refs: dict[str, str] = {}  # kind -> pane id or "@ref" of a pane in this tab

        for kind, beside, way in panes:
            name = pane_name(kind, project)
            argv = pane_argv(cfg, kind)
            have = named.get(name)
            if have and not have.ended and kind == "run" and run_held is False:
                if restart:
                    have = replace(have, status="ended")
                else:
                    if name in in_tab:
                        refs[kind] = have.pane
                        anchor = anchor or have.pane
                    notes.append(
                        f"{name}: the pane exists but no forge run holds this project; "
                        "run again with --restart to start it"
                    )
                    continue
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
            if kind == "run" and have is None and views_only and run_held is not True:
                # --rebuild refreshes what is looked at; it never starts the work.
                notes.append(
                    f"{name}: forge run is not running, and --rebuild does not start it; "
                    "`forge layout` opens the run tab and starts it"
                )
                continue
            if kind == "run" and have is None and run_held is True:
                # forge run is going already, started outside Herdr. A second one
                # in a pane would find the project taken and exit at once.
                notes.append(
                    f"{name}: forge run is already going for this project (started elsewhere), "
                    "so no run pane is made; the other panes show it"
                )
                continue
            ref = f"@{kind}"
            # --restart of a pane that sits in another tab (the earlier layout's):
            # it is made anew in this tab, and the old one is closed after.
            moved = have if have and have.ended and name not in in_tab else None
            if have and have.ended and moved is None:
                # --restart: start the new pane beside the old one, then close the old.
                steps.append(
                    Step(
                        "pane.split",
                        {"direction": way or "right", "pane": have.pane, "argv": argv},
                        f"restart {name}",
                        save=kind,
                    )
                )
                steps.append(Step("pane.close", {"pane": have.pane}, f"close the ended {name}"))
                steps.append(
                    Step("pane.rename", {"pane": ref, "name": name}, f"name the pane {name}")
                )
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
                                "tab": tab_name,
                                "argv": argv,
                                "focus": False,
                            },
                            f"make the space {space_name} with its {tab_name} tab and {name}",
                            save=kind,
                        )
                    )
                    # Its id is looked up by name once it exists (``apply``).
                    found = Space("@space", space_name)
                else:
                    steps.append(
                        Step(
                            "tab.new",
                            {
                                "name": tab_name,
                                "space": found.id,
                                "folder": folder,
                                "argv": argv,
                                "focus": False,
                            },
                            f"make the {tab_name} tab in {space_name} with {name}",
                            save=kind,
                        )
                    )
                anchor = ref
            else:
                near = refs.get(beside) if beside else None
                # With no pane to go beside (it was not made), it goes right of the first.
                steps.append(
                    Step(
                        "pane.split",
                        {
                            "direction": way if near else "right",
                            "pane": near or anchor,
                            "argv": argv,
                        },
                        f"start {name}",
                        save=kind,
                    )
                )
            steps.append(Step("pane.rename", {"pane": ref, "name": name}, f"name the pane {name}"))
            if moved is not None:
                steps.append(
                    Step("pane.close", {"pane": moved.pane}, f"close the ended {name} it replaces")
                )
            refs[kind] = ref
    earlier = next((t for t in found.tabs if t.name == OLD_TAB), None) if found else None
    old = sorted(
        p.name
        for p in (earlier.panes if earlier else ())
        if p.name.startswith(("forge-watch:", "forge-queue:"))
    )
    if earlier is not None and old:
        closing = {s.args.get("pane") for s in steps if s.command == "pane.close"}
        kept = sorted(
            p.name
            for p in earlier.panes
            if p.name not in old and p.name.startswith("forge-") and p.pane not in closing
        )
        note = (
            f"the tab `{OLD_TAB}` is from the earlier layout; its panes {', '.join(old)} "
            "are no longer used. "
        )
        if kept:
            note += (
                f"Do not close it as a whole: it still holds {', '.join(kept)}, which this "
                "layout keeps using. Close only the panes that are no longer used."
            )
        else:
            note += "You can close it."
        notes.append(note)
    return steps, notes


# ---- running the steps --------------------------------------------------


def _resolve(args: dict[str, Any], saved: dict[str, str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in args.items():
        if isinstance(value, str) and value.startswith("@") and value[1:] in saved:
            value = saved[value[1:]]
        out[key] = value
    return out


def apply(
    steps: list[Step],
    run: Runner,
    pane_of: Callable[[str], str] | None = None,
    space_of: Callable[[str], str] | None = None,
) -> Result:
    """Run the steps in order and stop at the first that fails.

    ``pane.split`` answers with the new pane's id. ``space.new`` and ``tab.new``
    answer with the new *terminal*; its pane is then looked up in the listing
    (``pane_of``), which is how the restore-spaces script that works against
    the real Herdr does it. A later ``tab.new`` in a space these steps made
    names it ``"@space"``; its id is looked up by name (``space_of``).
    """
    saved: dict[str, str] = {}
    outcomes: list[Outcome] = []
    for step in steps:
        args = _resolve(step.args, saved)
        try:
            reply = run(step.command, args)
            if step.save:
                pane = reply.get("pane")
                terminal = reply.get("terminal")
                if not pane and isinstance(terminal, str) and terminal and pane_of is not None:
                    pane = pane_of(terminal)
                if not isinstance(pane, str) or not pane:
                    raise HerdrError(f"{step.command} did not return a pane id: {reply}")
                saved[step.save] = pane
            if step.command == "space.new" and space_of is not None:
                made = space_of(str(args.get("name") or ""))
                if not made:
                    raise HerdrError(f"the new space {args.get('name')!r} is not in the listing")
                saved["space"] = made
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
    return with_titles(parse_ls(_call([herdr_bin(), "ls"])), read_titles())


def pane_of_terminal(terminal: str, ls: Callable[[], list[Space]] | None = None) -> str:
    """The pane that shows ``terminal`` now, from a fresh listing ("" if none)."""
    for space in (ls or read_layout)():
        for tab in space.tabs:
            for pane in tab.panes:
                if pane.terminal == terminal:
                    return pane.pane
    return ""


def runner() -> Runner:
    binary = herdr_bin()

    def run(command: str, args: dict[str, Any]) -> dict[str, Any]:
        data = _call([binary, "do", command, json.dumps(args)])
        return data if isinstance(data, dict) else {}

    return run


def view_tabs_to_close(
    cfg: Config, existing: list[Space], space: str = ""
) -> tuple[list[Step], list[str], list[Space]]:
    """For ``--rebuild``: the steps that close the status and agents tabs, notes
    about a tab that is left alone, and the layout as it will be afterwards.

    Only the views are closed (the board, the lead's decisions, the seats):
    they hold nothing, and after forge is updated they still run the old code.
    The run tab is never closed: ``forge run`` is the work itself. A tab that
    holds a pane forge did not make is left as it is.
    """
    project = cfg.project.name
    space_name = space or project
    steps: list[Step] = []
    notes: list[str] = []
    after: list[Space] = []
    for sp in existing:
        if sp.name != space_name:
            after.append(sp)
            continue
        tabs = []
        for tab in sp.tabs:
            if tab.name not in (STATUS_TAB, AGENTS_TAB):
                tabs.append(tab)
                continue
            ours = [p for p in tab.panes if _is_view(p.name, project)]
            others = [p.name or "an unnamed pane" for p in tab.panes if p not in ours]
            if others:
                tabs.append(tab)
                notes.append(
                    f"the tab `{tab.name}` was not closed: it holds {', '.join(others)}, "
                    "which forge did not make"
                )
                continue
            steps.append(
                Step(
                    "tab.close",
                    {"id": tab.id, "confirmed": True},
                    f"close the {tab.name} tab, to make it again",
                )
            )
        if tabs:  # a space whose last tab closes goes with it
            after.append(replace(sp, tabs=tuple(tabs)))
    return steps, notes, after


def _is_view(name: str, project: str) -> bool:
    """A pane forge made that only shows something (not ``forge run``)."""
    return name.endswith(f":{project}") and name.startswith(
        ("forge-board:", "forge-lead:", "forge-agent-")
    )


def layout(
    cfg: Config,
    *,
    dry_run: bool = False,
    restart: bool = False,
    rebuild: bool = False,
    space: str = "",
    ls: Callable[[], list[Space]] | None = None,
    run: Runner | None = None,
) -> Result:
    """Plan, and unless ``dry_run`` apply, the layout for ``cfg``. With
    ``rebuild`` the view tabs are closed first and made again."""
    try:
        current = (ls or read_layout)()
    except HerdrError as exc:
        return Result.fail(str(exc), 1)
    from forge import service

    closing: list[Step] = []
    kept: list[str] = []
    if rebuild:
        closing, kept, current = view_tabs_to_close(cfg, current, space)
    steps, notes = plan_with_notes(
        cfg,
        current,
        space=space,
        restart=restart,
        run_held=service._lock_held(cfg),
        views_only=rebuild,
    )
    steps = [*closing, *steps]
    notes = [*kept, *notes]
    if ls is None and current and not read_titles():
        notes.append(
            f"pane names could not be read from {docs_path()}, so existing forge panes "
            "cannot be recognised; check the steps before running them"
        )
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
        listing = ls or read_layout
        result = apply(
            steps,
            run or runner(),
            lambda term: pane_of_terminal(term, listing),
            lambda name: next((s.id for s in listing() if s.name == name), ""),
        )
    except HerdrError as exc:
        return Result.fail(str(exc), 1, **data)
    result.data = data | result.data
    result.message += note_text
    return result
