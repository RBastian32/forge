"""Matched coding and review trials on the offline workflow fixtures."""

from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
from functools import cache
from pathlib import Path
from typing import Any

from forge import config, engines
from forge import workflow_benchmark as ab
from forge.engines.base import Launch
from forge.env import clean_env
from forge.records import write_json_atomic
from forge.runner import run_session

MODELS = {"claude": "claude-sonnet-5-5", "codex": "gpt-6.3-astra"}
PAIRS = (("claude", "codex"), ("codex", "claude"), ("claude", "claude"))
Row = dict[str, Any]


def live_call(engine: str, role: str, prompt: str, fields: list[str]) -> tuple[dict[str, str], Row]:
    model = MODELS[engine]
    if engine == "codex":
        calls: list[Row] = []
        answer = ab.live_call(model, role, prompt, fields, calls)
        return answer, calls[0]

    client = engines.get("claude")
    instruction = "Return only a JSON object with the string field " + json.dumps(fields[0]) + ". "
    launch = Launch(
        [
            "claude",
            "-p",
            instruction + prompt,
            "--model",
            model,
            "--effort",
            "low",
            "--max-turns",
            "1",
            "--max-budget-usd",
            "1",
            "--no-session-persistence",
            "--strict-mcp-config",
            "--disable-slash-commands",
            "--tools",
            "",
            "--setting-sources",
            "",
            "--system-prompt",
            "This is an isolated functional benchmark. No tools or files.",
            "--verbose",
            "--output-format",
            "stream-json",
        ]
    )
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        result = run_session(
            client,
            launch,
            session_id=role,
            cwd=home,
            env=clean_env(),
            log_path=home / "events.jsonl",
            header={"kind": "route-benchmark"},
            timeout=120,
            kill_grace=2,
        )
        totals = result.totals
        if (
            result.exit_code
            or not totals.finished
            or not sum(totals.sent.values())
            or totals.is_error
            or totals.tools
            or totals.model != model
        ):
            raise RuntimeError(
                f"Claude {role} failed: {result.exit_code}, {totals.subtype}"
                f", model={totals.model!r}, status={totals.api_status}"
            )
        cost, kind = client.cost(totals, config.Route("claude", model, "low"), ab.settings(home))
        return client.structured(totals, launch), dict(
            seconds=round(result.wall_seconds, 3),
            tokens=sum(totals.sent.values()) + totals.output_tokens,
            cached=totals.sent.get("cache_read", 0),
            output=totals.output_tokens,
            cost=cost,
            cost_kind=kind,
        )


def compare(folder: Path, case: str, repeat: int, chrome: Any, *, live: bool = False) -> list[Row]:
    """Share only the first draft across reviewers. Save each call for offline replay."""
    root = folder / f"{case}-{repeat}"

    draft = root / "claude-draft.json"
    if draft.exists() or not live:
        observation = json.loads(draft.read_text())["observation"]
    else:
        observation = ab.observe(chrome, case)

    @cache
    def score(code: str) -> dict[str, bool]:
        return ab.grade(chrome, case, code)

    def pair(coder: str, reviewer: str) -> Row:
        arm = f"{coder}-{reviewer}"
        calls: list[Row] = []

        def ask(role: str, prompt: str, fields: list[str]) -> dict[str, str]:
            if role == "planner":
                # Hold discovery and acceptance constant across both providers.
                return dict(
                    goal="Implement the requested function.",
                    check="Observe a representative example.",
                    validation="Check the requested behavior on unseen inputs.",
                )
            engine = coder if role == "coder" else reviewer
            stage = (
                f"{coder}-draft"
                if not calls
                else arm + ("-review" if role == "reviewer" else "-repair")
            )
            path = root / f"{stage}.json"
            digest = hashlib.sha256(
                json.dumps(
                    [ab.digest(case), repeat, stage, MODELS[engine], "low", role, prompt, fields]
                ).encode()
            ).hexdigest()
            if path.exists() or not live:
                data = json.loads(path.read_text())
                if (
                    data["digest"] != digest
                    or data["role"] != role
                    or data["model"] != MODELS[engine]
                ):
                    raise ValueError(f"Fixture or prompt mismatch: {path}")
                answer, usage = data["answer"], data["usage"]
            else:
                answer, usage = live_call(engine, role, prompt, fields)
            if not isinstance(answer, dict) or not all(
                isinstance(answer.get(k), str) for k in fields
            ):
                raise ValueError(f"Invalid {engine} answer for {role}")
            if live and not path.exists():
                write_json_atomic(
                    path,
                    dict(
                        digest=digest,
                        answer=answer,
                        usage=usage,
                        model=MODELS[engine],
                        role=role,
                        **({"observation": observation} if path == draft else {}),
                    ),
                )
            calls.append(usage | dict(stage=stage, role=role, engine=engine, model=MODELS[engine]))
            return answer

        with tempfile.TemporaryDirectory() as tmp:
            row = ab.trial(Path(tmp), case, chrome, ask, observation=observation, grader=score)
        return row | dict(arm=arm, repeat=repeat, calls=calls)

    return [pair(*p) for p in PAIRS]


def summary(rows: list[Row]) -> dict[str, Row]:
    totals: dict[str, Row] = {}
    for row in rows:
        stats = totals.setdefault(
            row["arm"],
            dict(
                trials=0,
                first_pass=0,
                accepted=0,
                checks=0,
                passed=0,
                repairs=0,
                flags=0,
                seconds=0.0,
                tokens=0,
                output=0,
                cached=0,
            ),
        )
        stats["trials"] += 1
        stats["first_pass"] += all(row["first"].values())
        stats["accepted"] += all(row["final"].values())
        stats["checks"] += len(row["final"])
        stats["passed"] += sum(row["final"].values())
        stats["repairs"] += row["repair"]
        stats["flags"] += bool(row["review"])
        for call in row["calls"]:
            for key in ("seconds", "tokens", "output", "cached"):
                stats[key] = round(stats[key] + call[key], 3)
    return totals


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument(
        "--live", action="store_true", help="Spend subscription usage for missing calls"
    )
    parser.add_argument("--repeats", type=int, choices=range(1, 11), default=2)
    parser.add_argument("--cases", nargs="+", choices=list(ab.CASES), default=list(ab.CASES))
    args = parser.parse_args()

    def run(job: tuple[str, int]) -> list[Row]:
        case, n = job
        with ab.lab() as chrome:
            result = compare(args.folder, case, n, chrome, live=args.live)
        print(
            f"{case} {n}: "
            + " ".join(f"{r['arm']}={sum(r['final'].values())}/{len(r['final'])}" for r in result),
            flush=True,
        )
        return result

    jobs = [(case, n) for n in range(1, args.repeats + 1) for case in dict.fromkeys(args.cases)]
    path = args.folder / "report.json"
    saved = json.loads(path.read_text()) if path.exists() else None
    if saved is not None and args.live:
        previous = {(t["case"], t["repeat"]) for t in saved["trials"]}
        if previous != set(jobs):
            raise ValueError("Report covers different trials. Choose a fresh folder.")
    with ThreadPoolExecutor(max_workers=2) as pool:
        rows = [r for batch in pool.map(run, jobs) for r in batch]
    report: Row = dict(
        summary=summary(rows),
        trials=[
            {
                k: v
                for k, v in row.items()
                if k
                in ("case", "arm", "repeat", "first", "final", "repair", "review", "calls", "state")
            }
            for row in rows
        ],
    )
    if saved is not None:
        original = {(t["case"], t["repeat"], t["arm"]): t for t in saved["trials"]}
        for t in report["trials"]:
            key = (t["case"], t["repeat"], t["arm"])
            if original.get(key) != t:
                raise ValueError(f"Replay and saved results disagree for {key}")
    elif args.live:
        write_json_atomic(path, report)
    print(json.dumps(report["summary"], indent=2))


if __name__ == "__main__":
    main()
