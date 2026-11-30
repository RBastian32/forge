"""``forge eval judge``: replay past findings through the judge and compare
its rulings with what the human decided.

The data is ``docs/evidence/findings-and-decisions.jsonl`` (163 review
findings from the sandbox project) and ``judge-eval-labels.jsonl`` beside it:
56 findings for which the human's decision says plainly whether the finding
had to be fixed (27) or was accepted as it was (29). Each bead's labelled
findings go to the judge in one session, exactly as in the live loop, and the
report says how often the judge agrees.

What this measures, and what it does not: the evidence has each bead's title
and the reviewer's finding text, but not the bead's full spec or the diff, so
the judge rules from less than it has in the live loop. ``--specs DIR`` reads
each bead's description, design and acceptance criteria from the tracker of the
project in ``DIR`` (it only reads), which is much closer to the live loop; the
diff is still missing. And the precedents shipped with forge were written from
these same decisions; run with ``--precedents none`` to see the judge without
them.

This command calls a real model. It has a spend cap and is never run by the
tests, which use a fake engine.
"""

from __future__ import annotations

import dataclasses
import re
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from forge import brief, engines, findings, precedents, sandbox
from forge import config as config_mod
from forge.api import Result
from forge.config import Config, Route
from forge.engines.base import SessionSpec
from forge.findings import Finding
from forge.records import read_json, read_jsonl, write_json_atomic
from forge.runner import SessionResult, run_session

DATA_NAME = "findings-and-decisions.jsonl"
LABELS_NAME = "judge-eval-labels.jsonl"
NOT_BLOCKING = ("not_blocking", "follow_up")  # both mean: do not send it back


@dataclass
class Case:
    """One bead's labelled findings: what the judge sees in one session."""

    bead: str
    title: str
    findings: list[Finding]
    expected: dict[str, str]  # finding id -> "blocks" or "not_blocking"
    decisions: dict[str, str]  # finding id -> the human's words
    spec: str = ""  # the bead's full spec, when --specs found it


@dataclass
class Outcome:
    bead: str
    finding: str
    title: str
    expected: str
    ruling: str  # the judge's ruling, or "" when it gave none
    reason: str = ""
    decision: str = ""

    @property
    def agrees(self) -> bool:
        if self.expected == "blocks":
            return self.ruling == "blocks"
        return self.ruling in NOT_BLOCKING


@dataclass
class Report:
    outcomes: list[Outcome] = field(default_factory=list)
    cost_usd: float = 0.0
    sessions: int = 0
    skipped: list[str] = field(default_factory=list)  # beads not run (cap reached, errors)
    unknown_costs: int = 0  # sessions whose engine reported no cost
    precedents: str = "seed"
    label: str = ""

    def summary(self) -> dict[str, Any]:
        ruled = [o for o in self.outcomes if o.ruling]
        fix = [o for o in ruled if o.expected == "blocks"]
        accept = [o for o in ruled if o.expected == "not_blocking"]
        blocked = [o for o in ruled if o.ruling == "blocks"]
        return {
            "findings": len(self.outcomes),
            "ruled": len(ruled),
            "agree": sum(o.agrees for o in ruled),
            "agreement": _share(sum(o.agrees for o in ruled), len(ruled)),
            # Agreement alone flatters a lenient judge: "never block" scores the
            # share of findings the human accepted. Kappa is agreement beyond
            # what chance would give; the two rates say where the errors are.
            "kappa": kappa([(o.expected == "blocks", o.ruling == "blocks") for o in ruled]),
            "blocks": len(blocked),
            "blocks_the_human_wanted": sum(o.expected == "blocks" for o in blocked),
            "human_said_fix": len(fix),
            "judge_blocked_those": sum(o.ruling == "blocks" for o in fix),
            "human_accepted": len(accept),
            "judge_let_those_pass": sum(o.ruling in NOT_BLOCKING for o in accept),
            "spec_questions": sum(o.ruling == "spec_question" for o in ruled),
            "no_ruling": len(self.outcomes) - len(ruled),
            "cost_usd": round(self.cost_usd, 4),
            "unknown_costs": self.unknown_costs,
            "sessions": self.sessions,
            "skipped_beads": self.skipped,
            "precedents": self.precedents,
            "judge": self.label,
        }


def _share(part: int, whole: int) -> float:
    return round(part / whole, 3) if whole else 0.0


def kappa(pairs: list[tuple[bool, bool]]) -> float:
    """Cohen's kappa for (the human blocked, the judge blocked) pairs: 0 is no
    better than chance, 1 is full agreement."""
    n = len(pairs)
    if not n:
        return 0.0
    observed = sum(a == b for a, b in pairs) / n
    human = sum(a for a, _ in pairs) / n
    judge = sum(b for _, b in pairs) / n
    chance = human * judge + (1 - human) * (1 - judge)
    return round((observed - chance) / (1 - chance), 2) if chance < 1 else 0.0


def mcnemar(only_first: int, only_second: int) -> float:
    """Exact two-sided p-value that two judges are equally often right, from
    the findings only one of them got right."""
    import math

    n = only_first + only_second
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, k) for k in range(min(only_first, only_second) + 1)) / 2**n
    return float(round(min(1.0, 2 * tail), 3))


def _load_outcomes(path: Path) -> tuple[str, dict[tuple[str, str], dict[str, Any]]]:
    data = read_json(path, None)
    if not isinstance(data, dict) or not isinstance(data.get("outcomes"), list):
        raise ValueError(f"{path} is not a saved `forge eval judge` result")
    label = f"{data.get('judge', '?')} ({path.name})"
    return label, {(str(o["bead"]), str(o["finding"])): o for o in data["outcomes"]}


def compare(first: Path, second: Path) -> Result:
    """Two saved runs on the same findings: which judge is right more often."""
    try:
        name_a, a = _load_outcomes(first)
        name_b, b = _load_outcomes(second)
    except (OSError, ValueError) as exc:
        return Result.fail(str(exc), 2)
    shared = sorted(set(a) & set(b))
    if not shared:
        return Result.fail("The two files have no finding in common.", 2)
    both = sum(a[k]["agrees"] and b[k]["agrees"] for k in shared)
    only_a = [k for k in shared if a[k]["agrees"] and not b[k]["agrees"]]
    only_b = [k for k in shared if b[k]["agrees"] and not a[k]["agrees"]]
    p = mcnemar(len(only_a), len(only_b))
    n = len(shared)
    verdict = (
        "The difference could easily be chance."
        if p > 0.05
        else "The difference is unlikely to be chance."
    )
    lines = [
        f"{n} findings ruled by both.",
        f"  A: {name_a}: right on {both + len(only_a)} ({(both + len(only_a)) / n:.0%})",
        f"  B: {name_b}: right on {both + len(only_b)} ({(both + len(only_b)) / n:.0%})",
        f"  only A right: {len(only_a)}; only B right: {len(only_b)}; both right: {both}",
        f"  McNemar p = {p}. {verdict}",
    ]
    return Result(
        True,
        "\n".join(lines),
        data={
            "findings": n,
            "a": name_a,
            "b": name_b,
            "both_right": both,
            "only_a": len(only_a),
            "only_b": len(only_b),
            "p": p,
        },
    )


def panel(paths: list[Path]) -> Result:
    """What a panel of the saved judges would do: act where all of them agree,
    hold the finding for the human where they do not."""
    try:
        runs = [_load_outcomes(path) for path in paths]
    except (OSError, ValueError) as exc:
        return Result.fail(str(exc), 2)
    if len(runs) < 2:
        return Result.fail("A panel needs at least two saved runs.", 2)
    shared = sorted(set.intersection(*[set(outcomes) for _, outcomes in runs]))
    if not shared:
        return Result.fail("The files have no finding in common.", 2)
    acted: list[tuple[bool, bool]] = []  # (the human blocked, the panel blocked)
    held_fix = held_accept = 0
    for key in shared:
        votes = {outcomes[key]["ruling"] == "blocks" for _, outcomes in runs}
        asked = any(outcomes[key]["ruling"] in ("spec_question", "") for _, outcomes in runs)
        human = runs[0][1][key]["expected"] == "blocks"
        if len(votes) > 1 or asked:
            held_fix += human
            held_accept += not human
        else:
            acted.append((human, votes.pop()))
    right = sum(h == p for h, p in acted)
    n, held = len(shared), held_fix + held_accept
    blocked = [h for h, p in acted if p]
    passed = [h for h, p in acted if not p]
    lines = [
        "Panel: " + "; ".join(name for name, _ in runs),
        f"{n} findings. The panel is unanimous on {len(acted)} ({len(acted) / n:.0%}) and "
        f"holds {held} for the human ({held_fix} the human said fix, {held_accept} accepted).",
    ]
    if acted:
        lines += [
            f"  where it acts, it agrees with the human on {right} of {len(acted)} "
            f"({right / len(acted):.0%}); kappa {kappa(acted)}",
            f"  it blocks {len(blocked)}: the human wanted {sum(blocked)} of them fixed",
            f"  it lets {len(passed)} pass: the human wanted {sum(passed)} of them fixed",
        ]
    return Result(
        True,
        "\n".join(lines),
        data={
            "findings": n,
            "acted": len(acted),
            "held": held,
            "held_fix": held_fix,
            "held_accept": held_accept,
            "agree_when_acting": right,
            "kappa": kappa(acted),
            "blocks": len(blocked),
            "blocks_the_human_wanted": sum(blocked),
            "passes": len(passed),
            "passes_the_human_wanted_fixed": sum(passed),
            "judges": [name for name, _ in runs],
        },
    )


def default_data_dir() -> Path:
    """``docs/evidence`` of the forge checkout this code runs from."""
    return Path(__file__).resolve().parents[2] / "docs" / "evidence"


_PLACE = re.compile(r"([\w./\-* ]+?\.(?:py|c|h|sh|md|toml|json|txt)|[\w./-]+/Makefile):(\d+)")


def _finding(index: int, row: dict[str, Any], number: int) -> Finding:
    text = " ".join(str(row.get("text", "")).split())
    place = _PLACE.search(text)
    file = place.group(1).replace(" ", "") if place else "(see the finding)"
    line = int(place.group(2)) if place else 0
    first = re.split(r"(?<=[.!?]) ", text, maxsplit=1)[0]
    return Finding(
        id=f"e{number}",
        file=file,
        line=line,
        severity="P0",
        reported_severity="P0",
        title=first[:140],
        problem=text,
        evidence="(given in the finding text)",
        spec="(the reviewer named none separately)",
        round=int(row.get("round") or 1),
        proposed=True,
    )


def load_cases(data_dir: Path | None = None) -> list[Case]:
    """The labelled findings, grouped by bead in the order of the evidence."""
    folder = data_dir or default_data_dir()
    rows = list(read_jsonl(folder / DATA_NAME))
    labels = list(read_jsonl(folder / LABELS_NAME))
    if not rows or not labels:
        raise FileNotFoundError(f"{DATA_NAME} and {LABELS_NAME} are needed in {folder}")
    cases: dict[str, Case] = {}
    for label in labels:
        index = int(label["index"])
        row = rows[index]
        start = " ".join(str(row.get("text", "")).split())[:60]
        if row.get("kind") != "finding" or start != label.get("starts"):
            raise ValueError(
                f"label {index} does not match the evidence file (the files are out of step)"
            )
        case = cases.setdefault(
            row["bead"], Case(row["bead"], str(row.get("title", "")), [], {}, {})
        )
        finding = _finding(index, row, len(case.findings) + 1)
        case.findings.append(finding)
        case.expected[finding.id] = str(label["expected"])
        case.decisions[finding.id] = str(label.get("decision", ""))
    return list(cases.values())


def add_specs(cases: list[Case], show: Callable[[str], Any]) -> int:
    """Fill in each case's spec from a tracker; returns how many were found.

    ``show`` is a tracker's ``show``: it only reads. A bead the tracker does not
    have keeps the title-only note.
    """
    found = 0
    for case in cases:
        try:
            bead = show(case.bead)
        except Exception:  # noqa: BLE001 - a missing bead must not stop the replay
            continue
        if bead.description.strip() or bead.acceptance.strip() or bead.design.strip():
            case.spec = bead.spec()
            found += 1
    return found


def as_rulings(cases: list[Case]) -> list[Any]:
    """The labelled findings as past rulings, for the judge's lookup."""
    from forge import rulings

    return [
        rulings.Ruling(
            bead=case.bead,
            finding=f.id,
            text=" ".join(f.problem.split())[: rulings.MAX_TEXT],
            ruling=rulings.FIX if case.expected[f.id] == "blocks" else rulings.ACCEPT,
            words=case.decisions.get(f.id, ""),
            file=f.file,
        )
        for case in cases
        for f in case.findings
    ]


def similar_for(case: Case, pool: list[Any], human: str) -> str:
    """The nearest past rulings for a case, never from the case's own bead: the
    judge must not be shown the answer it is being tested on."""
    from forge import rulings

    queries = [f"{f.problem} {f.file}" for f in case.findings]
    return rulings.render_rows(pool, queries, human=human, exclude_bead=case.bead)


def build_prompt(case: Case, rules: str, human: str, similar: str = "") -> str:
    """The judge's prompt for one case: what there is of the bead, the
    findings, the precedents, then the same role prompt as in the live loop."""
    parts = [
        "# Session brief",
        "",
        f"- Bead: `{case.bead}`: {case.title}",
        "- Your role: judge",
        "",
        "## The bead",
        "",
        *(
            [case.spec]
            if case.spec
            else [
                f"## {case.title}",
                "",
                "(Only the title of this bead is on record. Rule from the title, the findings "
                "and the precedents; a finding about a case the title does not suggest is in "
                "scope is outside the supported range.)",
            ]
        ),
        "",
        "## Findings to rule on",
        "",
        findings.render(case.findings),
        "",
        "## Precedents",
        "",
        rules or "(none)",
        "",
        *([similar, ""] if similar else []),
        brief.role_prompt("judge").replace("{human}", human),
    ]
    return "\n".join(parts)


def _precedent_text(choice: str, cfg: Config) -> str:
    if choice == "none":
        return ""
    if choice == "seed":
        return "\n".join(
            line for line in precedents.seed_text().splitlines() if line.startswith(("-", "##"))
        )
    if choice == "project":
        return precedents.load(cfg)
    path = Path(choice).expanduser()
    return "\n".join(
        line for line in path.read_text().splitlines() if line.lstrip().startswith(("-", "##"))
    )


def fallback_config(human: str = "the human") -> Config:
    """A configuration for running the eval outside any project."""
    root = Path(tempfile.mkdtemp(prefix="forge-eval-"))
    return config_mod.from_dict(
        {"project": {"bead_prefix": "evl", "human": human or "human"}, "ship": {"mode": "local"}},
        root,
    )


def run(
    cfg: Config,
    *,
    data_dir: Path | None = None,
    max_usd: float = 5.0,
    per_session_usd: float = 0.5,
    limit: int = 0,
    precedents_from: str = "seed",
    dry_run: bool = False,
    out: Path | None = None,
    progress: Callable[[str], None] | None = None,
    show: Callable[[str], Any] | None = None,
    judge: Route | None = None,
    past_rulings: bool = False,
) -> Result:
    """Replay the labelled findings through the judge.

    Stops starting sessions once ``max_usd`` is reached (each session also gets
    its own cap), so the whole run cannot cost much more than the cap.
    """
    try:
        cases = load_cases(data_dir)
    except (OSError, ValueError, LookupError) as exc:
        return Result.fail(f"Cannot load the evaluation data: {exc}", 2)
    pool = as_rulings(cases) if past_rulings else []  # before --limit: the whole set
    if limit:
        cases = cases[:limit]
    with_spec = add_specs(cases, show) if show is not None else 0
    spec_note = f"; full spec for {with_spec} of {len(cases)} beads" if show is not None else ""
    if judge is not None:
        # Another model in the judge's seat, for this replay only.
        cfg = dataclasses.replace(cfg, routing=dataclasses.replace(cfg.routing, judge=judge))
    route = cfg.routing.judge
    rules = _precedent_text(precedents_from, cfg)
    human = cfg.project.human
    total = sum(len(c.findings) for c in cases)
    if dry_run:
        text = (
            f"{len(cases)} beads, {total} labelled findings; judge on {route.label()}"
            f"{' @' + route.effort if route.effort else ''}; precedents: {precedents_from}"
            f"{spec_note}; "
            f"cap ${max_usd:.2f} (${per_session_usd:.2f} per session). Nothing was run.\n\n"
            "The prompt for the first bead:\n\n"
            + build_prompt(cases[0], rules, human, similar_for(cases[0], pool, human))
        )
        return Result(True, text, data={"beads": len(cases), "findings": total, "dry_run": True})

    report = Report(precedents=precedents_from, label=route.label())
    engine_name = route.engine
    work = cfg.state_dir / "eval"
    for case in cases:
        left = max_usd - report.cost_usd
        if left < 0.05:
            report.skipped.append(case.bead)
            continue
        budget = min(per_session_usd, left)
        prompt = build_prompt(case, rules, human, similar_for(case, pool, human))
        result = _judge(cfg, case, prompt, budget, work, engine_name)
        report.sessions += 1
        engine = engines.get(engine_name)
        cost, _ = engine.cost(result.totals, route, cfg)
        if cost is None:
            # An engine that reports no cost must not make the cap meaningless:
            # count the session at its own cap.
            report.unknown_costs += 1
            cost = budget
        report.cost_usd += cost
        rulings = _rulings(result.structured)
        for finding in case.findings:
            ruling, reason = rulings.get(finding.id, ("", ""))
            report.outcomes.append(
                Outcome(
                    case.bead,
                    finding.id,
                    finding.title,
                    case.expected[finding.id],
                    ruling,
                    reason,
                    case.decisions[finding.id],
                )
            )
        if progress:
            got = sum(1 for f in case.findings if f.id in rulings)
            progress(
                f"{case.bead}: {got}/{len(case.findings)} ruled, ${report.cost_usd:.2f} est. so far"
            )
    summary = report.summary()
    summary["beads_with_spec"] = with_spec
    summary["past_rulings"] = past_rulings
    data = {**summary, "outcomes": [o.__dict__ | {"agrees": o.agrees} for o in report.outcomes]}
    target = out or (work / f"judge-{time.strftime('%Y%m%d-%H%M%S')}.json")
    write_json_atomic(target, data)
    return Result(
        True, render(report) + f"\n\nSaved to {target}", data={**data, "file": str(target)}
    )


def _judge(
    cfg: Config, case: Case, prompt: str, budget: float, work: Path, engine_name: str
) -> SessionResult:
    engine = engines.get(engine_name)
    session_id = f"eval-{case.bead}-{int(time.time() * 1000) % 10_000_000}"
    scratch = work / "scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    spec = SessionSpec(
        session_id=session_id,
        role="judge",
        bead=case.bead,
        prompt=prompt,
        route=cfg.routing.judge,
        cwd=scratch,
        cfg=cfg,
        work_dir=work / "sessions" / session_id,
        max_turns=cfg.budget.judge.max_turns,
        max_usd=budget,
        schema=findings.RULINGS_SCHEMA,
    )
    env = sandbox.session_env(
        cfg, role="judge", bead=case.bead, session_id=session_id, worktree=scratch
    )
    return run_session(
        engine,
        engine.launch(spec),
        session_id=session_id,
        cwd=scratch,
        env=env,
        log_path=work / "logs" / f"{session_id}.jsonl",
        header={"engine": engine_name, "role": "judge", "bead": case.bead, "kind": "eval"},
        timeout=900,
        kill_grace=20,
    )


def _rulings(data: Any) -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    if isinstance(data, dict) and isinstance(data.get("rulings"), list):
        for item in data["rulings"]:
            if isinstance(item, dict) and item.get("id") and item.get("ruling") in findings.RULINGS:
                out[str(item["id"])] = (
                    str(item["ruling"]),
                    " ".join(str(item.get("reason", "")).split()),
                )
    return out


def render(report: Report) -> str:
    s = report.summary()
    lines = [
        f"Judge evaluation: {s['judge']}, precedents: {s['precedents']}",
        "",
        f"Agreement with the human: {s['agree']} of {s['ruled']} findings ({s['agreement']:.0%})",
        f"  the human said fix:      the judge blocked {s['judge_blocked_those']} of "
        f"{s['human_said_fix']}",
        f"  the human accepted:      the judge let {s['judge_let_those_pass']} of "
        f"{s['human_accepted']} pass",
        f"  asked the human instead: {s['spec_questions']}    gave no ruling: {s['no_ruling']}",
        f"  of the {s['blocks']} findings the judge blocked, the human wanted "
        f"{s['blocks_the_human_wanted']} fixed",
        f"  kappa {s['kappa']} (0 = no better than chance, 1 = full agreement)",
        f"Cost: ${s['cost_usd']:.2f} est. in {s['sessions']} sessions",
    ]
    if s["unknown_costs"]:
        lines.append(
            f"  ({s['unknown_costs']} sessions reported no cost; each is counted at its "
            "per-session cap)"
        )
    if s["skipped_beads"]:
        lines.append(
            f"Not run (spend cap reached): {len(s['skipped_beads'])} beads: "
            + ", ".join(s["skipped_beads"])
        )
    wrong = [o for o in report.outcomes if o.ruling and not o.agrees]
    if wrong:
        lines += ["", "Where the judge and the human differ:"]
        for o in wrong:
            lines.append(
                f"- {o.bead} {o.finding}: the human: {o.expected} ({o.decision}); "
                f"the judge: {o.ruling} ({o.reason[:160]})"
            )
            lines.append(f"    {o.title[:150]}")
    if report.precedents == "seed":
        lines += [
            "",
            "Note: the shipped precedents were written from these same decisions, so this "
            "figure flatters the judge. Compare with --precedents none.",
        ]
    return "\n".join(lines)


def register(add: Any) -> None:
    import argparse

    def handler(args: argparse.Namespace) -> Result:
        from forge import cli
        from forge.config import ConfigError

        cli._human_only(args, "eval")
        files = [Path(f).expanduser() for f in args.files]
        if args.what == "compare":
            if len(files) != 2:
                return Result.fail("Usage: forge eval compare <first.json> <second.json>", 2)
            return compare(files[0], files[1])
        if args.what == "panel":
            return panel(files)
        if files:
            return Result.fail("forge eval judge takes no file; did you mean compare or panel?", 2)
        try:
            cfg = cli._project(args).cfg
        except ConfigError:
            cfg = fallback_config()
        judge = None
        if args.judge:
            from forge import routes

            try:
                judge = routes.parse_spec(args.judge, "judge")
            except routes.RouteError as exc:
                return Result.fail(str(exc), 2)
        show = None
        if args.specs:
            from forge.beads import BdTracker

            show = BdTracker(Path(args.specs).expanduser().resolve()).show
        return run(
            cfg,
            show=show,
            judge=judge,
            past_rulings=args.rulings,
            data_dir=Path(args.data) if args.data else None,
            max_usd=args.max_usd,
            per_session_usd=args.per_session_usd,
            limit=args.limit,
            precedents_from=args.precedents,
            dry_run=args.dry_run,
            out=Path(args.out) if args.out else None,
            progress=None if args.json else lambda text: print(text, flush=True),
        )

    p = add("eval", handler, "Replay past findings through the judge and compare with the human.")
    p.add_argument(
        "what",
        choices=("judge", "compare", "panel"),
        help="judge: replay; compare: two saved runs; panel: saved runs voting together",
    )
    p.add_argument("files", nargs="*", help="saved results (--out files), for compare and panel")
    p.add_argument(
        "--judge",
        metavar="SPEC",
        help="replay on another model, as in forge route set (sonnet, haiku, codex-med, "
        "engine:model@effort)",
    )
    p.add_argument(
        "--max-usd", type=float, default=5.0, help="stop starting sessions at this spend"
    )
    p.add_argument("--per-session-usd", type=float, default=0.5)
    p.add_argument("--limit", type=int, default=0, help="only the first N beads")
    p.add_argument(
        "--precedents",
        default="seed",
        help="seed (shipped rules), none, project (this project's file) or a file path",
    )
    p.add_argument("--data", help="folder with the evidence and labels (default: docs/evidence)")
    p.add_argument(
        "--specs",
        metavar="DIR",
        help="read each bead's full spec from the tracker of the project in DIR (read only)",
    )
    p.add_argument(
        "--rulings",
        action="store_true",
        help="show the judge the most similar labelled findings from the other beads "
        "(held out: never the bead being judged)",
    )
    p.add_argument("--dry-run", action="store_true", help="show what would run; call no model")
    p.add_argument("--out", help="where to save the results as JSON")
