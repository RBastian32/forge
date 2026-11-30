"""``forge migrate``: turn a loop-engineering project into a forge project.

``migrate`` does every check first and changes nothing unless ``dry_run`` is
false. It never deletes or rewrites anything of the old install: beads keep
their ``loop:`` and ``round:`` labels, and ``.loop/`` stays where it is.
"""

from __future__ import annotations

import importlib
import json
import re
import subprocess
import tomllib
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from forge import config as config_mod
from forge import precedents, registry
from forge.api import Result
from forge.config import Config, ConfigError

ENGINES = ("claude", "codex", "agy", "fw")
CLAUDE_DEFAULTS = {"coder": "claude-opus-5-5", "reviewer": "claude-sonnet-5-5"}
PROJECT_KEYS = (
    "CODER",
    "REVIEWER",
    "HUMAN",
    "BEAD_PREFIX",
    "SHIP_MODE",
    "PRIMARY",
    "CODER_WORKTREE",
    "REVIEWER_WORKTREE",
)
GITIGNORE = (".forge/state/", ".forge/logs/")
FACT_SECTIONS = (
    "What the project is",
    "Tech stack",
    "Key directories",
    "External services",
    "Review method (for the reviewer)",
)
NEEDS_NOTE = {"merge-wait": "forge's merge queue handles it", "rebased": "forge checks it"}

ProcessLister = Callable[[], list[str]]


def ps_lines() -> list[str]:
    """The command line of every process (empty when ``ps`` fails)."""
    try:
        out = subprocess.run(
            ["ps", "-axo", "command="], capture_output=True, text=True, check=False
        ).stdout
    except OSError:
        return []
    return out.splitlines()


@dataclass
class Old:
    """The settings read from the old install."""

    source: str = ""
    coder: str = ""
    reviewer: str = ""
    human: str = ""
    prefix: str = ""
    mode: str = ""
    account: str = ""
    primary: str = ""
    coder_tree: str = ""
    reviewer_tree: str = ""
    engines: dict[str, str] = field(default_factory=dict)
    models: dict[str, str] = field(default_factory=dict)
    efforts: dict[str, str] = field(default_factory=dict)
    gate: str = ""
    facts: str = ""
    missing: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def _clean(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1]
    return value


def parse_project_md(text: str) -> dict[str, str]:
    """The first ``KEY=value`` line of each key (what layout.sh's key_value read)."""
    values: dict[str, str] = {}
    for line in text.splitlines():
        m = re.match(r"^([A-Z][A-Z_]*)=(.*)$", line)
        if m and m.group(1) not in values:
            values[m.group(1)] = _clean(m.group(2))
    return values


def _sections(text: str) -> dict[str, str]:
    out: dict[str, list[str]] = {}
    current = ""
    for line in text.splitlines():
        if line.startswith("## "):
            current = line[3:].strip()
            out[current] = []
        elif current:
            out[current].append(line)
    return {k: "\n".join(v).strip() for k, v in out.items()}


def gate_and_facts(text: str) -> tuple[str, str]:
    """The gate command and the human-written sections of project.md."""
    sections = _sections(text)
    gate = ""
    m = re.search(
        r"The gate:\s*```[a-z]*\n(.*?)```", sections.get("Format commands and gate", ""), re.S
    )
    if m:
        gate = m.group(1).strip()
    parts = []
    for title in FACT_SECTIONS:
        body = sections.get(title, "")
        body = "\n".join(
            line
            for line in body.splitlines()
            if not line.startswith("The reviewer always runs the default method")
        ).strip()
        if not body or "{{" in body or body.rstrip(".").strip().lower() == "none":
            continue
        parts.append(f"## {title}\n\n{body}")
    return gate, "\n\n".join(parts)


def read_old(directory: Path) -> Old:
    old = Old()
    loop_dir = directory / ".loop"
    toml_path = loop_dir / "loop.toml"
    md_path = loop_dir / "project.md"
    md_text = md_path.read_text() if md_path.is_file() else ""
    if md_text:
        old.gate, old.facts = gate_and_facts(md_text)
    if toml_path.is_file():
        old.source = ".loop/loop.toml"
        try:
            data = tomllib.loads(toml_path.read_text())
        except tomllib.TOMLDecodeError as exc:
            old.problems.append(f".loop/loop.toml is not valid TOML: {exc}")
            return old

        def get(table: str, key: str, required: bool = True) -> str:
            value = data.get(table, {}).get(key)
            if value is None or value == "" or "{{" in str(value):
                if required:
                    old.missing.append(f"{table}.{key}")
                return ""
            return str(value)

        old.primary = get("project", "primary")
        old.prefix = get("project", "bead_prefix")
        old.human = get("project", "human")
        old.mode = get("ship", "mode")
        old.account = get("ship", "github_account", required=False)
        for role in ("coder", "reviewer"):
            name = get(role, "name")
            setattr(old, role, name)
            setattr(old, f"{role}_tree", get(role, "worktree"))
            old.engines[role] = get(role, "engine", required=False) or "claude"
            old.models[role] = get(role, "model", required=False)
            old.efforts[role] = get(role, "effort", required=False)
        return old
    if md_path.is_file():
        old.source = ".loop/project.md"
        v = parse_project_md(md_text)
        for key in PROJECT_KEYS:
            if not v.get(key) or "{{" in v[key]:
                old.missing.append(key)
        clean = {k: ("" if "{{" in x else x) for k, x in v.items()}
        old.coder, old.reviewer, old.human = (
            clean.get("CODER", ""),
            clean.get("REVIEWER", ""),
            clean.get("HUMAN", ""),
        )
        old.prefix, old.mode = clean.get("BEAD_PREFIX", ""), clean.get("SHIP_MODE", "")
        old.account = clean.get("GITHUB_ACCOUNT", "")
        old.primary = clean.get("PRIMARY", "")
        old.coder_tree, old.reviewer_tree = (
            clean.get("CODER_WORKTREE", ""),
            clean.get("REVIEWER_WORKTREE", ""),
        )
        for role in ("coder", "reviewer"):
            up = role.upper()
            old.engines[role] = clean.get(f"{up}_ENGINE") or "claude"
            old.models[role] = clean.get(f"{up}_MODEL", "")
        return old
    old.problems.append("no .loop/loop.toml or .loop/project.md found: this is not a loop project")
    return old


# ---- writing forge.toml -------------------------------------------------


def _s(value: str) -> str:
    return json.dumps(value)


def _multiline(text: str) -> str:
    body = text.replace("\\", "\\\\").replace('"""', '\\"""')
    return f'"""\n{body}\n"""'


def route_model(old: Old, role: str) -> str:
    engine, model = old.engines[role], old.models[role]
    if engine == "claude" and not model:
        return CLAUDE_DEFAULTS[role]
    return model


def render_toml(old: Old, primary: Path) -> str:
    lines = [
        "# forge.toml, written by `forge migrate` from " + old.source + ".",
        "# Routing: only [routing.standard] comes from the old install; the other",
        "# tiers keep forge's defaults. Check with `forge config check`.",
        "",
        "[project]",
        f"name = {_s(primary.name)}",
        f"bead_prefix = {_s(old.prefix)}",
        f"human = {_s(old.human)}",
    ]
    if old.gate:
        lines.append(f"gate = {_s(old.gate)}")
    if old.facts:
        lines.append(f"facts = {_multiline(old.facts)}")
    lines += ["", "[agents]", f"coder = {_s(old.coder)}", f"reviewer = {_s(old.reviewer)}", ""]
    lines += ["[ship]", f"mode = {_s(old.mode)}"]
    if old.account:
        lines.append(f"github_account = {_s(old.account)}")
    lines += [
        "",
        "[slots]",
        "coder = 1",
        "",
        "# The old worktrees are reused as they are.",
        "[worktrees]",
        f"coder = [{_s(old.coder_tree)}]",
        f"reviewer = {_s(old.reviewer_tree)}",
    ]
    for role in ("coder", "reviewer"):
        lines += ["", f"[routing.standard.{role}]", f"engine = {_s(old.engines[role])}"]
        model = route_model(old, role)
        lines.append(f"model = {_s(model)}")
        if old.efforts.get(role):
            lines.append(f"effort = {_s(old.efforts[role])}")
    return "\n".join(lines) + "\n"


def validate_old(old: Old) -> list[str]:
    errors = list(old.problems)
    if errors:
        return errors
    if old.missing:
        where = old.source or "the old install"
        errors.append(f"{where} is missing: " + ", ".join(old.missing))
        return errors
    for role in ("coder", "reviewer"):
        engine = old.engines[role]
        if engine not in ENGINES:
            errors.append(f"{role} engine {engine!r} is not one of {', '.join(ENGINES)}")
        elif engine == "fw" and not old.models[role]:
            errors.append(
                f"{role} engine is fw but no model is set: fw needs one, "
                "for example deepseek-flash-latest[1m]"
            )
    return errors


# ---- beads --------------------------------------------------------------


def bead_report(directory: Path, cfg: Config, bd: str = "bd") -> tuple[dict[str, Any], list[str]]:
    from forge.beads import BdTracker, TrackerError

    warnings: list[str] = []
    try:
        beads = BdTracker(directory, bd=bd, retries=1, backoff=0.0).list()
    except TrackerError as exc:
        return {}, [f"Could not read the beads ({exc}); the bead report is skipped."]
    counts = Counter(b.loop or "new" for b in beads)
    no_tier = [b.id for b in beads if not b.tier and not b.is_epic]
    queued = {s: [b.id for b in beads if b.loop == s] for s in NEEDS_NOTE}
    stranger = {b.id: b.assignee for b in beads if b.assignee and cfg.role_of(b.assignee) is None}
    report = {
        "open": len(beads),
        "by_state": dict(sorted(counts.items())),
        "without_tier": no_tier,
        "merge_queue": queued,
        "unknown_assignee": stranger,
    }
    return report, warnings


# ---- the command --------------------------------------------------------


def _is_git_checkout(directory: Path) -> bool:
    return (directory / ".git").exists()


def _running(directory: Path, lister: ProcessLister) -> list[str]:
    targets = {str(directory / ".loop" / "run.sh"), str(directory.resolve() / ".loop" / "run.sh")}
    return [line for line in lister() if any(t in line for t in targets)]


def _load_interactive() -> Any:
    try:
        return importlib.import_module("forge.setup.interactive")
    except ImportError:
        return None


def migrate(
    directory: Path,
    *,
    dry_run: bool = True,
    force: bool = False,
    precedents_file: Path | None = None,
    processes: ProcessLister = ps_lines,
    interactive: Callable[[], Any] = _load_interactive,
    bd: str = "bd",
) -> Result:
    directory = directory.resolve()
    refusals: list[str] = []
    if not _is_git_checkout(directory):
        refusals.append(f"{directory} is not a git checkout.")
    if (directory / config_mod.CONFIG_NAME).exists() and not force:
        refusals.append("forge.toml already exists here. Use --force to replace it.")
    busy = _running(directory, processes)
    if busy:
        refusals.append(
            "A run.sh loop is running for this project; stop it first "
            f"(found: {busy[0].strip()[:120]})."
        )
    old = read_old(directory)
    refusals += validate_old(old)
    if precedents_file is not None and not precedents_file.is_file():
        refusals.append(f"--precedents file {precedents_file} cannot be read.")
    cfg: Config | None = None
    toml_text = ""
    if not refusals:
        toml_text = render_toml(old, directory)
        try:
            cfg = config_mod.from_dict(tomllib.loads(toml_text), directory)
        except ConfigError as exc:
            refusals += [
                f"the forge.toml built from the old settings is not valid: {e}" for e in exc.errors
            ]
    if refusals or cfg is None:
        return Result.fail(
            "Nothing was changed. Fix these first:\n" + "\n".join(f"  - {r}" for r in refusals),
            2,
            refusals=refusals,
            dry_run=dry_run,
            changed=[],
        )

    warnings: list[str] = []
    if old.primary and Path(old.primary).resolve() != directory:
        warnings.append(
            f"The old PRIMARY ({old.primary}) is not this directory; {directory} is used."
        )
    for label, tree in (("coder", old.coder_tree), ("reviewer", old.reviewer_tree)):
        if not Path(tree).is_dir():
            warnings.append(f"The old {label} worktree {tree} does not exist yet.")
    report, bead_warnings = bead_report(directory, cfg, bd)
    warnings += bead_warnings

    rules: list[str] = []
    if precedents_file is not None:
        rules = [
            line.strip()[2:].strip()
            for line in precedents_file.read_text().splitlines()
            if line.strip().startswith("- ") and line.strip()[2:].strip()
        ]
    gitignore = directory / ".gitignore"
    have = gitignore.read_text().splitlines() if gitignore.exists() else []
    ignore_add = [g for g in GITIGNORE if g not in have]
    planned = [
        f"write {config_mod.CONFIG_NAME}",
        f"create {cfg.precedents_path.relative_to(directory)} (if missing)",
    ]
    if rules:
        planned.append(f"append {len(rules)} precedent(s)")
    if ignore_add:
        planned.append("add to .gitignore: " + ", ".join(ignore_add))
    planned.append("write the interactive section of CLAUDE.md and AGENTS.md")

    changed: list[str] = []
    manual: list[str] = []
    appended = 0
    if not dry_run:
        (directory / config_mod.CONFIG_NAME).write_text(toml_text)
        changed.append(config_mod.CONFIG_NAME)
        before = cfg.precedents_path.exists()
        precedents.ensure(cfg)
        if not before:
            changed.append(str(cfg.precedents_path.relative_to(directory)))
        for rule in rules:
            if precedents.append(cfg, rule, source="migrated"):
                appended += 1
        if appended:
            changed.append(f"{cfg.precedents_path.relative_to(directory)} (+{appended} rules)")
        if ignore_add:
            text = gitignore.read_text() if gitignore.exists() else ""
            if text and not text.endswith("\n"):
                text += "\n"
            gitignore.write_text(text + "\n".join(ignore_add) + "\n")
            changed.append(".gitignore")
    module = interactive()
    if module is None:
        manual.append(
            "Replace the LOOP INTERACTIVE block in CLAUDE.md and AGENTS.md by hand "
            "(forge.setup.interactive is not available yet)."
        )
    elif not dry_run:
        for name in ("CLAUDE.md", "AGENTS.md"):
            try:
                outcome = module.install(directory / name, cfg)
                changed.append(f"{name} ({outcome})")
            except Exception as exc:
                manual.append(f"Could not update {name}: {exc}")

    message = _report(
        old, directory, cfg, report, warnings, planned, changed, manual, dry_run, route_note=True
    )
    if not dry_run:
        registry.add(cfg.primary, cfg.project.name)  # the app lists it from now on
    return Result(
        True,
        message,
        data={
            "dry_run": dry_run,
            "source": old.source,
            "planned": planned,
            "changed": changed,
            "manual": manual,
            "warnings": warnings,
            "beads": report,
            "forge_toml": toml_text,
        },
    )


def _report(
    old: Old,
    directory: Path,
    cfg: Config,
    beads: dict[str, Any],
    warnings: list[str],
    planned: list[str],
    changed: list[str],
    manual: list[str],
    dry_run: bool,
    route_note: bool,
) -> str:
    out = [
        f"Read {old.source}: coder {old.coder} ({old.engines['coder']}), "
        f"reviewer {old.reviewer} ({old.engines['reviewer']}), human {old.human}, "
        f"ship mode {old.mode}, bead prefix {old.prefix}."
    ]
    if dry_run:
        out.append("Dry run: nothing was changed. With --apply forge would:")
        out += [f"  - {p}" for p in planned]
    else:
        out.append("Changed:")
        out += [f"  - {c}" for c in changed]
    out.append(
        "Routing: the old coder and reviewer became [routing.standard] only. Everything else "
        "uses forge's defaults, which may be other models than this project used: trivial "
        "beads on the local model, hard beads on Opus with a Codex review, the judge and the "
        "planner on Opus, the tier classifier on Haiku. `forge route` shows the result; change "
        "it in forge.toml or with `forge route set`."
    )
    if beads:
        states = ", ".join(f"{s}: {n}" for s, n in beads["by_state"].items()) or "none"
        out.append(f"Open beads: {beads['open']} ({states}). Beads are not rewritten.")
        if beads["without_tier"]:
            out.append(
                f"  - {len(beads['without_tier'])} without a tier label; forge will classify them: "
                + ", ".join(beads["without_tier"])
            )
        for state, ids in beads["merge_queue"].items():
            if ids:
                out.append(f"  - {len(ids)} in {state} ({NEEDS_NOTE[state]}): " + ", ".join(ids))
        if beads["unknown_assignee"]:
            out.append(
                "  - assigned to a name forge does not know: "
                + ", ".join(f"{i} ({a})" for i, a in beads["unknown_assignee"].items())
            )
    out += [f"Warning: {w}" for w in warnings]
    if manual:
        out.append("Needs you:")
        out += [f"  - {m}" for m in manual]
    out.append(
        ".loop/ was left in place; delete it once forge runs well. Stop using run.sh from now on."
    )
    out.append(
        "Next: `forge migrate --apply`, then `forge doctor`, then `forge run`."
        if dry_run
        else "Next: `forge doctor`, then `forge run`."
    )
    return "\n".join(out)
