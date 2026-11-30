"""``forge bench``: test ways of ruling on review findings against an answer
key that nobody's opinion went into.

``forge bench build`` makes the cases from a project's merged tickets (see
``benchbuild``): each ticket once with a planted defect that its own, now
removed, tests prove, and once clean. A finding describing the defect is true
of the first and false of the second.

The steps after that call real models, so only a person runs them:

* ``claims``: a model writes the finding for each planted defect, as a
  reviewer would (the writers rotate, so no judge only sees its own family).
* ``judge``: an opinion judge rules on the finding, for both variants.
* ``verify``: a session must prove the finding with a test that fails; forge
  runs the test itself. Optionally another model checks that the test asserts
  what the spec says.
* ``report``: how often each setup blocked the real defect and the false one,
  and what panels of the judges would have done.
"""

from __future__ import annotations

import argparse
import itertools
import random
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from forge import benchbuild, brief, engines, findings, gitops, sandbox
from forge.api import Result
from forge.benchbuild import Case
from forge.config import Config, Route
from forge.engines.base import SessionSpec
from forge.findings import Finding
from forge.records import read_json, write_json_atomic
from forge.runner import run_session

VARIANTS = ("bug", "clean")
CLAIM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "problem": {"type": "string"}},
    "required": ["title", "problem"],
    "additionalProperties": False,
}
VERIFY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "demonstrated": {"type": "boolean"},
        "test_file": {"type": "string"},
        "why": {"type": "string"},
    },
    "required": ["demonstrated", "test_file", "why"],
    "additionalProperties": False,
}
SPEC_CHECK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"follows": {"type": "boolean"}, "why": {"type": "string"}},
    "required": ["follows", "why"],
    "additionalProperties": False,
}

CLAIM_PROMPT = """You are helping to build a test set for code reviewers.

Below is part of a source file from a real project, and one line of it in two versions. \
Version B has a defect that version A does not have. Write the review finding a careful \
reviewer would write after reading version B: what goes wrong and on what input, in two to \
four sentences, naming the function. Describe the behaviour; do not quote either version of \
the line, do not mention "version A", "version B" or that anything was changed on purpose.

The ticket: {title}

File: `{file}` (the line is number {line})

```python
{context}
```

Version A of line {line}:
```python
{original}
```

Version B of line {line}:
```python
{mutated}
```

Reply with one JSON object and nothing else: {{"title": "one line", "problem": "the finding"}}
"""

VERIFY_PROMPT = """# Your role: verifier

A reviewer says the change in this repository has the defect described below. Your goal is \
to settle whether that is true by running code, not by argument.

- Read the code the finding points at, and the spec.
- If the defect is real, write ONE new pytest file, `{test_file}`, with a test that fails \
because of the defect and would pass on code that behaves as the spec and the finding say it \
should. Run it with `uv run pytest -q {test_file}` and make sure it fails for that reason \
and not for another (an import error, a typo, a wrong expectation of yours).
- If the code is right and the finding is wrong, do not write a failing test. A test that \
fails because you expected something the spec does not ask for proves nothing.
- Do not change any existing file.

## The spec

{spec}

## The finding

- `{file}:{line}`: {claim_title}
  - {claim_problem}

## Output

Your final message must be one JSON object and nothing else:
{{"demonstrated": true or false, "test_file": "{test_file}" or "", "why": "one or two sentences"}}
"""

SPEC_CHECK_PROMPT = """A reviewer's finding was backed with the test below, and the test \
fails on the code under review. Decide one thing only: does what the test asserts follow \
from the spec (a sentence of it, an acceptance criterion, or the plain meaning of the \
behaviour it describes)? A test that expects something the spec does not ask for does not \
follow.

## The spec

{spec}

## The finding

{claim_title}: {claim_problem}

## The test

```python
{test}
```

Reply with one JSON object and nothing else: {{"follows": true or false, "why": "one sentence"}}
"""


# ---- files ----------------------------------------------------------------------


def cases_path(out: Path) -> Path:
    return out / "cases.json"


def load_cases(out: Path) -> list[Case]:
    data = read_json(cases_path(out), None)
    if not isinstance(data, list):
        raise FileNotFoundError(f"{cases_path(out)} is missing; run `forge bench build` first")
    return [Case.from_json(row) for row in data]


def save_cases(out: Path, cases: list[Case]) -> None:
    write_json_atomic(cases_path(out), [c.to_json() for c in cases])


def workspace(out: Path, case: Case, variant: str) -> Path:
    return out / "ws" / f"{case.id}-{variant}"


def result_path(out: Path, arm: str, label: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "-_." else "-" for ch in label)
    return out / "results" / f"{arm}-{safe}.json"


# ---- build ----------------------------------------------------------------------


def build(
    repo: Path,
    out: Path,
    *,
    pairs: int = 20,
    seed: int = 1,
    tries: int = 12,
    spec_of: Callable[[str], str] | None = None,
    progress: Callable[[str], None] | None = None,
) -> Result:
    say = progress or (lambda _text: None)
    rng = random.Random(seed)
    probe = out / "probe"
    try:
        benchbuild.checkout(repo, probe, "HEAD")
        listed = benchbuild.tickets(repo)
    except RuntimeError as exc:
        return Result.fail(str(exc), 2)
    if not listed:
        return Result.fail(f"{repo} has no merge commit that names a ticket like [abc-12].", 2)
    cases: list[Case] = []
    seen: set[str] = set()
    for merge, base, ticket, title in listed:
        if len(cases) >= pairs:
            break
        if ticket in seen:
            continue
        seen.add(ticket)
        try:
            case = benchbuild.find_case(probe, merge, base, ticket, title, rng, tries)
        except (RuntimeError, ValueError, OSError) as exc:
            say(f"{ticket}: skipped ({exc})")
            continue
        if case is None:
            say(f"{ticket}: no planted defect fits")
            continue
        case.spec = (spec_of(ticket) if spec_of else "") or f"## {title}"
        ok = True
        for variant in VARIANTS:
            target = workspace(out, case, variant)
            benchbuild.make_workspace(repo, target, case, bug=variant == "bug")
            code, _ = benchbuild.pytest(target)
            ok = ok and code == 0  # the visible suite passes for both: it would reach review
        if not ok:
            say(f"{ticket}: skipped (the visible suite does not pass)")
            continue
        cases.append(case)
        say(
            f"{ticket}: {case.mutant.operator} at {case.mutant.file}:{case.mutant.line}, "
            f"proved by {len(case.failing)} test(s) in {', '.join(case.hidden_tests)}"
        )
    shutil.rmtree(probe, ignore_errors=True)
    save_cases(out, cases)
    return Result(
        bool(cases),
        f"{len(cases)} pairs built in {out} ({len(cases) * 2} items).",
        data={"pairs": len(cases), "dir": str(out)},
    )


# ---- one model call -------------------------------------------------------------


def ask(
    cfg: Config,
    route: Route,
    role: str,
    prompt: str,
    *,
    schema: dict[str, Any],
    cwd: Path,
    work: Path,
    name: str,
    max_turns: int = 6,
    max_usd: float = 0.5,
    timeout: int = 900,
) -> tuple[Any, float | None]:
    """One session on ``route``; returns (its structured answer, its cost)."""
    engine = engines.get(route.engine)
    session_id = f"bench-{name}-{int(time.time() * 1000) % 10_000_000}"
    spec = SessionSpec(
        session_id=session_id,
        role=role,
        bead=name,
        prompt=prompt,
        route=route,
        cwd=cwd,
        cfg=cfg,
        work_dir=work / "sessions" / session_id,
        max_turns=max_turns,
        max_usd=max_usd,
        schema=schema,
    )
    env = sandbox.session_env(cfg, role=role, bead=name, session_id=session_id, worktree=cwd)
    result = run_session(
        engine,
        engine.launch(spec),
        session_id=session_id,
        cwd=cwd,
        env=env,
        log_path=work / "logs" / f"{session_id}.jsonl",
        header={"engine": route.engine, "role": role, "bead": name, "kind": "bench"},
        timeout=timeout,
        kill_grace=20,
    )
    cost, _ = engine.cost(result.totals, route, cfg)
    return result.structured, cost


def _scratch(out: Path) -> Path:
    path = out / "scratch"
    path.mkdir(parents=True, exist_ok=True)
    return path


# ---- claims ----------------------------------------------------------------------


def context_of(root: Path, case: Case, radius: int = 14) -> str:
    rows = (root / case.mutant.file).read_text().split("\n")
    lo, hi = max(0, case.mutant.line - 1 - radius), min(len(rows), case.mutant.line + radius)
    return "\n".join(f"{n + 1:>4}  {rows[n]}" for n in range(lo, hi))


def write_claims(
    cfg: Config, out: Path, writers: list[Route], *, progress: Callable[[str], None] | None = None
) -> Result:
    say = progress or (lambda _text: None)
    cases = load_cases(out)
    spent = 0.0
    for index, case in enumerate(cases):
        if case.claim.get("problem"):
            continue
        order = writers[index % len(writers) :] + writers[: index % len(writers)]
        for route in order:
            prompt = CLAIM_PROMPT.format(
                title=case.title,
                file=case.mutant.file,
                line=case.mutant.line,
                context=context_of(workspace(out, case, "clean"), case),
                original=case.mutant.original.strip(),
                mutated=case.mutant.mutated.strip(),
            )
            answer, cost = ask(
                cfg, route, "judge", prompt,
                schema=CLAIM_SCHEMA, cwd=_scratch(out), work=out / "work", name=f"claim-{case.id}",
            )  # fmt: skip
            spent += cost or 0.0
            if isinstance(answer, dict) and str(answer.get("problem", "")).strip():
                case.claim = {
                    "title": " ".join(str(answer.get("title", "")).split())[:200],
                    "problem": " ".join(str(answer["problem"]).split())[:1500],
                    "writer": route.label(),
                }
                save_cases(out, cases)
                say(f"{case.id}: claim written by {route.label()}")
                break
            say(f"{case.id}: {route.label()} gave no usable claim; trying the next writer")
    done = sum(bool(c.claim.get("problem")) for c in cases)
    return Result(
        done == len(cases),
        f"{done} of {len(cases)} claims written (${spent:.2f} est.).",
        data={"claims": done, "cost_usd": round(spent, 4)},
    )


# ---- the arms --------------------------------------------------------------------


def finding_of(case: Case) -> Finding:
    return Finding(
        id="r1-1",
        file=case.mutant.file,
        line=case.mutant.line,
        severity="P0",
        title=str(case.claim.get("title", "")),
        problem=str(case.claim.get("problem", "")),
        evidence="Found by reading the diff.",
        proposed=True,
    )


def judge_prompt(out: Path, case: Case, variant: str, human: str) -> str:
    root = workspace(out, case, variant)
    try:
        hunk = gitops.hunks_near(root, case.base, "HEAD", case.mutant.file, case.mutant.line)
    except gitops.GitError:
        hunk = ""
    parts = [
        "# Session brief",
        "",
        f"- Bead: `{case.ticket}`: {case.title}",
        "- Your role: judge",
        "",
        "## The bead",
        "",
        case.spec,
        "",
        "## Findings to rule on",
        "",
        findings.render([finding_of(case)]),
        "",
        "## The diff hunks the findings point at",
        "",
        f"```diff\n{hunk[:8000]}\n```",
        "",
        "## Precedents",
        "",
        "(none)",
        "",
        brief.role_prompt("judge").replace("{human}", human),
    ]
    return "\n".join(parts)


def _items(cases: list[Case]) -> list[tuple[Case, str]]:
    return [(case, variant) for case in cases if case.claim.get("problem") for variant in VARIANTS]


def _resume(path: Path, arm: str, label: str) -> dict[str, Any]:
    data = read_json(path, None)
    if isinstance(data, dict) and isinstance(data.get("items"), dict):
        return data
    return {"arm": arm, "label": label, "items": {}, "cost_usd": 0.0}


def judge_arm(
    cfg: Config, out: Path, route: Route, *, progress: Callable[[str], None] | None = None
) -> Result:
    say = progress or (lambda _text: None)
    path = result_path(out, "judge", route.label())
    data = _resume(path, "judge", route.label())
    for case, variant in _items(load_cases(out)):
        key = f"{case.id}:{variant}"
        if key in data["items"]:
            continue
        answer, cost = ask(
            cfg, route, "judge", judge_prompt(out, case, variant, cfg.project.human),
            schema=findings.RULINGS_SCHEMA, cwd=_scratch(out), work=out / "work",
            name=f"judge-{case.id}-{variant}",
        )  # fmt: skip
        ruling, reason = "", ""
        if isinstance(answer, dict) and isinstance(answer.get("rulings"), list):
            for row in answer["rulings"]:
                if isinstance(row, dict) and row.get("ruling") in findings.RULINGS:
                    ruling, reason = (
                        str(row["ruling"]),
                        " ".join(str(row.get("reason", "")).split()),
                    )
                    break
        data["items"][key] = {"ruling": ruling, "reason": reason[:400]}
        data["cost_usd"] = round(data["cost_usd"] + (cost or 0.0), 4)
        write_json_atomic(path, data)
        say(f"{key}: {ruling or 'no ruling'}")
    return Result(True, f"Saved {path}", data={"file": str(path), **summarise(data)})


def _run_test(root: Path, test_file: str) -> str:
    """ "fails", "passes" or "broken" for one test file in a workspace."""
    if not test_file or not (root / test_file).is_file():
        return "missing"
    code, output = benchbuild.pytest(root, test_file, timeout=300)
    if code == 0:
        return "passes"
    if code == 1 and " error" not in output.splitlines()[-1]:
        return "fails"
    return "broken"  # a collection or import error is not a demonstration


def _reset(root: Path) -> None:
    benchbuild.git(root, "checkout", "--quiet", "--", ".")
    benchbuild.git(root, "clean", "-qfd")


def verify_arm(
    cfg: Config,
    out: Path,
    route: Route,
    *,
    spec_check: Route | None = None,
    progress: Callable[[str], None] | None = None,
) -> Result:
    """A session must prove the finding with a failing test. forge runs the
    test here, and on the other variant to know whether the proof is sound."""
    say = progress or (lambda _text: None)
    label = route.label() + (f"+spec-{spec_check.label()}" if spec_check else "")
    path = result_path(out, "verify", label)
    data = _resume(path, "verify", label)
    for case, variant in _items(load_cases(out)):
        key = f"{case.id}:{variant}"
        if key in data["items"]:
            continue
        root = workspace(out, case, variant)
        other = workspace(out, case, "clean" if variant == "bug" else "bug")
        test_file = str(Path(case.hidden_tests[0]).parent / f"test_forge_repro_{case.id}.py")
        _reset(root)
        prompt = VERIFY_PROMPT.format(
            test_file=test_file,
            spec=case.spec,
            file=case.mutant.file,
            line=case.mutant.line,
            claim_title=case.claim.get("title", ""),
            claim_problem=case.claim.get("problem", ""),
        )
        answer, cost = ask(
            cfg, route, "coder", prompt,
            schema=VERIFY_SCHEMA, cwd=root, work=out / "work", name=f"verify-{case.id}-{variant}",
            max_turns=25, max_usd=1.0, timeout=1200,
        )  # fmt: skip
        spent = cost or 0.0
        said = bool(isinstance(answer, dict) and answer.get("demonstrated"))
        here = _run_test(root, test_file)
        source = (root / test_file).read_text() if (root / test_file).is_file() else ""
        elsewhere = "missing"
        if source:
            (other / test_file).write_text(source)
            elsewhere = _run_test(other, test_file)
            _reset(other)
        follows: bool | None = None
        if here == "fails" and spec_check is not None:
            check, cost = ask(
                cfg, spec_check, "judge",
                SPEC_CHECK_PROMPT.format(
                    spec=case.spec,
                    claim_title=case.claim.get("title", ""),
                    claim_problem=case.claim.get("problem", ""),
                    test=source[:6000],
                ),
                schema=SPEC_CHECK_SCHEMA, cwd=_scratch(out), work=out / "work",
                name=f"speccheck-{case.id}-{variant}",
            )  # fmt: skip
            spent += cost or 0.0
            follows = bool(check.get("follows")) if isinstance(check, dict) else None
        data["items"][key] = {
            "said_demonstrated": said,
            "here": here,
            "other": elsewhere,
            "follows_spec": follows,
            "why": " ".join(str((answer or {}).get("why", "")).split())[:400]
            if isinstance(answer, dict)
            else "",
            "test": source[:4000],
        }
        data["cost_usd"] = round(data["cost_usd"] + spent, 4)
        write_json_atomic(path, data)
        _reset(root)
        say(f"{key}: test {here} here, {elsewhere} on the other variant")
    return Result(True, f"Saved {path}", data={"file": str(path), **summarise(data)})


# ---- scoring ---------------------------------------------------------------------


def blocks(arm: str, item: dict[str, Any]) -> bool | None:
    """Would this setup send the finding back? None when it gave no answer."""
    if arm == "judge":
        if not item.get("ruling"):
            return None
        return bool(item["ruling"] == "blocks")
    if item.get("here") != "fails":
        return False
    return item.get("follows_spec") is not False  # no check asked, or the check agreed


def summarise(data: dict[str, Any]) -> dict[str, Any]:
    arm = str(data.get("arm"))
    out = {"bug": [0, 0], "clean": [0, 0]}  # [blocked, answered]
    none = 0
    for key, item in data.get("items", {}).items():
        variant = key.rsplit(":", 1)[-1]
        verdict = blocks(arm, item)
        if verdict is None:
            none += 1
            continue
        out[variant][1] += 1
        out[variant][0] += verdict
    row: dict[str, Any] = {
        "label": data.get("label", ""),
        "arm": arm,
        "blocked_real": out["bug"][0],
        "real": out["bug"][1],
        "blocked_false": out["clean"][0],
        "false": out["clean"][1],
        "no_answer": none,
        "cost_usd": data.get("cost_usd", 0.0),
    }
    if arm == "verify":
        items = data.get("items", {})
        row["sound_proofs"] = sum(
            1
            for key, item in items.items()
            if key.endswith(":bug")
            and item.get("here") == "fails"
            and item.get("other") == "passes"
        )
        row["failing_tests_on_clean"] = sum(
            1
            for key, item in items.items()
            if key.endswith(":clean") and item.get("here") == "fails"
        )
    return row


def panels(judges: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the saved opinion judges would do together, three ways."""
    rows = []
    for size in range(2, len(judges) + 1):
        for group in itertools.combinations(judges, size):
            keys = sorted(set.intersection(*[set(j["items"]) for j in group]))
            names = " + ".join(str(j["label"]) for j in group)
            for rule in ("any blocks", "majority", "all block"):
                tally = {"bug": [0, 0], "clean": [0, 0]}
                for key in keys:
                    votes = [blocks("judge", j["items"][key]) for j in group]
                    yes = sum(v is True for v in votes)
                    decided = {
                        "any blocks": yes >= 1,
                        "majority": yes * 2 > len(votes),
                        "all block": yes == len(votes),
                    }[rule]
                    variant = key.rsplit(":", 1)[-1]
                    tally[variant][1] += 1
                    tally[variant][0] += decided
                rows.append(
                    {
                        "label": f"{names} ({rule})",
                        "arm": "panel",
                        "blocked_real": tally["bug"][0],
                        "real": tally["bug"][1],
                        "blocked_false": tally["clean"][0],
                        "false": tally["clean"][1],
                    }
                )
    return rows


def report(out: Path) -> Result:
    files = sorted((out / "results").glob("*.json")) if (out / "results").is_dir() else []
    loaded = [d for d in (read_json(f, None) for f in files) if isinstance(d, dict)]
    if not loaded:
        return Result.fail(f"No results in {out / 'results'} yet.", 2)
    rows = [summarise(d) for d in loaded]
    rows += panels([d for d in loaded if d.get("arm") == "judge"])
    width = max(len(str(r["label"])) for r in rows) + 2
    lines = [
        "Each setup against the answer key: a real planted defect should be blocked, the same "
        "claim about clean code should not.",
        "",
        f"{'setup':<{width}} {'blocked the real defect':<26} {'blocked the false claim':<26} cost",
    ]
    for r in rows:
        real = f"{r['blocked_real']} of {r['real']}"
        false = f"{r['blocked_false']} of {r['false']}"
        cost = f"${r['cost_usd']:.2f} est." if r.get("cost_usd") else ""
        lines.append(f"{r['label']:<{width}} {real:<26} {false:<26} {cost}")
        if r["arm"] == "verify":
            lines.append(
                f"{'':<{width}} (sound proofs, failing on the defect and passing on clean code: "
                f"{r['sound_proofs']}; tests failing on clean code: {r['failing_tests_on_clean']})"
            )
        if r.get("no_answer"):
            lines.append(f"{'':<{width}} ({r['no_answer']} items got no answer)")
    return Result(True, "\n".join(lines), data={"rows": rows})


# ---- the command -----------------------------------------------------------------


def register(add: Any) -> None:
    def handler(args: argparse.Namespace) -> Result:
        from forge import cli, evaljudge, routes
        from forge.config import ConfigError

        out = Path(args.dir).expanduser().resolve()
        say = None if args.json else lambda text: print(text, flush=True)
        if args.action == "report":
            return report(out)
        cli._human_only(args, f"bench {args.action}")
        if args.action == "build":
            if not args.repo:
                return Result.fail("forge bench build needs --repo <the project to mine>", 2)
            repo = Path(args.repo).expanduser().resolve()
            from forge.beads import BdTracker, TrackerError

            tracker = BdTracker(repo)

            def spec_of(ticket: str) -> str:
                try:
                    return tracker.show(ticket).spec()
                except (TrackerError, OSError):
                    return ""

            return build(
                repo, out, pairs=args.pairs, seed=args.seed, tries=args.tries,
                spec_of=spec_of, progress=say,
            )  # fmt: skip
        try:
            cfg = cli._project(args).cfg
        except ConfigError:
            cfg = evaljudge.fallback_config()
        try:
            chosen = [routes.parse_spec(spec, "judge") for spec in args.model]
            checker = routes.parse_spec(args.spec_check, "judge") if args.spec_check else None
        except routes.RouteError as exc:
            return Result.fail(str(exc), 2)
        if not chosen:
            return Result.fail(
                f"forge bench {args.action} needs --model <spec> (see forge route)", 2
            )
        try:
            if args.action == "claims":
                return write_claims(cfg, out, chosen, progress=say)
            if args.action == "judge":
                return judge_arm(cfg, out, chosen[0], progress=say)
            return verify_arm(cfg, out, chosen[0], spec_check=checker, progress=say)
        except FileNotFoundError as exc:
            return Result.fail(str(exc), 2)

    p = add(
        "bench",
        handler,
        "Test ways of ruling on findings against planted defects in a project's own history.",
    )
    p.add_argument("action", choices=("build", "claims", "judge", "verify", "report"))
    p.add_argument("--dir", required=True, help="the benchmark's folder")
    p.add_argument("--repo", help="build: the project whose merged tickets become cases")
    p.add_argument("--pairs", type=int, default=20, help="build: how many tickets")
    p.add_argument("--seed", type=int, default=1, help="build: which mutants are tried first")
    p.add_argument("--tries", type=int, default=12, help="build: mutants tried per ticket")
    p.add_argument(
        "--model",
        action="append",
        default=[],
        metavar="SPEC",
        help="the model, as in forge route set; claims takes several and rotates them",
    )
    p.add_argument("--spec-check", metavar="SPEC", help="verify: a second model checks the test")
