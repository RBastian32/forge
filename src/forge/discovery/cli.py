"""``forge investigate``: look before a plan is written, and read the report.

    forge investigate "<what you want>" --sample DIR   run the checks on a sample
    forge investigate "<what you want>" --docs DIR     search saved documents for evidence
    forge investigate "<what you want>" --research preview      the queries it would send
    forge investigate "<what you want>" --research public --topic "<public words>"
    forge investigate "<what you want>" --replay DIR   a recorded public search, offline
    forge investigate "<what you want>" --sample DIR --iterate   go on after the first pass:
                                                       design, validate and run follow-up checks
    forge investigate "<what you want>"                is a look needed at all?
    forge investigate --plan FILE [--sample DIR]       run a written investigation
    forge investigate "<what you want>" --ask          have the lead draft the plan
    forge investigate demo                             two fictional samples
    forge investigate show [id]                        the last report, or one by id
    forge investigate list                             the saved reports

It reads and reports. It never creates, assigns or changes a task: what to do
with a report stays with the person, through ``forge plan``.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from forge.api import Result
from forge.config import ConfigError

ACTIONS = ("demo", "show", "list")


def _out(args: argparse.Namespace) -> Path:
    from forge import cli

    if args.out:
        return Path(args.out)
    try:
        return cli._project(args).cfg.state_dir / "discovery"
    except ConfigError:
        # Not in a forge project: still local, still outside any repository.
        return Path.home() / ".forge" / "discovery"


def _result(done: Any) -> Result:
    if done.kind == "refused":
        return Result.fail(done.message, 2)
    data: dict[str, Any] = {"kind": done.kind, **(done.more or {})}
    if done.record:
        advice = done.record["analysis"]["recommendation"]
        data.update(
            id=done.record["id"],
            report=str(done.path),
            recommendation=advice["alternative"],
            cross_checked=advice["cross_checked"],
            next_check=done.record["analysis"]["next_check"],
            cost_usd=done.record["cost_usd"],
            # For whoever writes the plan: the same outcome as data.
            handoff=done.record["handoff"],
            public=done.record.get("public"),
        )
        if done.record.get("iteration"):
            data.update(
                rounds=len(done.record["iteration"]["rounds"]),
                stop=done.record["iteration"]["stop"]["reason"],
            )
    return Result(True, done.message, data=data)


def cmd_investigate(args: argparse.Namespace) -> Result:
    from forge import cli, discovery
    from forge.discovery import experiment, iterate, report
    from forge.discovery import plan as planning

    ctx = cli._ctx(args)
    helper = ctx.role == "helper"
    if not helper and (ctx.in_session or ctx.role != "human"):
        raise cli.UsageError(
            "`forge investigate` is for the person and the planning helper, not for a session "
            'that is building. If something needs a look, run: forge park "<the question>"'
        )
    if helper and args.ask:
        raise cli.UsageError("--ask spends on a model session: only the person can start it.")
    if helper and args.research == "public":
        raise cli.UsageError(
            "--research public sends search queries to public services: only the person can "
            "start it. A recording of an earlier search can be read with --replay."
        )
    if (args.topic or args.approve) and args.research != "public" and args.research != "preview":
        raise cli.UsageError("--topic and --approve go with --research preview or public.")
    out = _out(args)

    def say(line: str) -> None:
        if not args.json:
            print(line, flush=True)

    limits = {"max_checks": args.max_checks, "time_limit": args.time_limit}
    if wrong := discovery.limits_problem(args.max_checks, args.time_limit):
        # Before anything else: a run that cannot happen must not cost a session.
        return Result.fail(wrong, 2)
    if not args.iterate and (args.max_rounds is not None or args.iterate_seconds is not None):
        raise cli.UsageError("--max-rounds and --iterate-seconds go with --iterate.")
    max_rounds: int = iterate.ROUNDS if args.max_rounds is None else args.max_rounds
    iterate_seconds: float = (
        iterate.SECONDS if args.iterate_seconds is None else args.iterate_seconds
    )
    if args.iterate:
        if wrong := iterate.limits_problem(max_rounds, iterate_seconds):
            return Result.fail(wrong, 2)
        if args.no_experiment:
            raise cli.UsageError(
                "--iterate designs and runs follow-up experiments: it does not go with "
                "--no-experiment."
            )
        if args.what in ACTIONS:
            raise cli.UsageError(
                "--iterate goes with a request and a sample, not with "
                f"`forge investigate {args.what}`."
            )
    if args.what == "list":
        rows = report.listing(out)
        lines = [
            f"{r['id']}  {r['sample'] or '-':<20} {r['name']}  ·  {r['problem']}" for r in rows
        ]
        text = "\n".join(lines) or f"No reports yet in {out}."
        return Result(True, text, data={"reports": rows, "folder": str(out)})
    if args.what == "show":
        rows = report.listing(out)
        wanted = [r for r in rows if not args.ident or r["id"] == args.ident]
        if not wanted:
            missing = f"No report {args.ident!r}" if args.ident else "No reports yet"
            return Result.fail(f"{missing} in {out}. See: forge investigate list", 1)
        text = Path(wanted[0]["report"]).read_text()
        return Result(True, text.rstrip(), data=wanted[0])
    if args.what == "demo":
        texts, runs = [], []
        for name, folder in discovery.samples().items():
            say(f"── {name}: {discovery.DEMO_PROBLEM} ──")
            done = discovery.investigate(
                discovery.DEMO_PROBLEM, sample=folder, out=out, say=say, **limits
            )
            if done.kind != "report":
                return Result.fail(f"{name}: {done.message}", 1)
            texts.append(done.message.rstrip())
            runs.append({"sample": name, **_result(done).data})
            say("")
        saved = "\n".join(f"  {run['report']}" for run in runs)
        return Result(True, "\n\n".join(texts) + f"\n\nSaved:\n{saved}", data={"runs": runs})

    problem = args.what or ""
    sample = Path(args.sample) if args.sample else None
    docs = Path(args.docs) if args.docs else None
    web_limits = {
        key: value
        for key, value in (
            ("max_queries", args.max_queries),
            ("max_sources", args.max_sources),
            ("seconds", args.research_seconds),
        )
        if value is not None
    }
    drafted, source, cost = None, "a plan file", None
    if args.plan and args.ask:
        raise cli.UsageError("Give --plan or --ask, not both.")
    if args.plan:
        from forge.cli_more import _read_json_arg

        try:
            drafted = _read_json_arg(args.plan)
        except (OSError, ValueError) as exc:
            return Result.fail(f"Cannot read the plan: {exc}", 2)
    elif args.ask:
        if not problem.strip():
            raise cli.UsageError('forge investigate "<what you want>" --ask')
        try:
            project = cli._project(args)
        except ConfigError as exc:
            return Result.fail(f"--ask needs a forge project for its model route: {exc}", 2)
        names: list[str] = []
        if sample is not None:
            try:
                names = [p.relative_to(sample).as_posix() for p in experiment.files_of(sample)]
            except experiment.SampleError as exc:
                return Result.fail(str(exc), 2)
        say(
            f"Asking {project.cfg.agent_name('lead')} to draft the investigation "
            f"(one read-only session, up to ${planning.MAX_USD:.2f}) ..."
        )
        try:
            drafted, cost = planning.ask(project, problem, names)
        except RuntimeError as exc:
            return Result.fail(f"The plan could not be drafted: {exc}", 1)
        source = "model"
    elif not problem.strip():
        raise cli.UsageError('forge investigate "<what you want>" [--sample DIR]')
    done = discovery.investigate(
        problem,
        sample=sample,
        docs=docs,
        plan=drafted,
        source=source,
        out=out,
        say=say,
        cost=cost,
        web=args.research or "",
        topic=args.topic or "",
        approve=args.approve or "",
        replay=Path(args.replay) if args.replay else None,
        web_limits=web_limits,
        experiments=not args.no_experiment,
        iterate=bool(args.iterate),
        max_rounds=max_rounds,
        iterate_seconds=iterate_seconds,
        **limits,
    )
    result = _result(done)
    if done.kind == "report" and not args.json:
        result.message = f"\n{done.message.rstrip()}\n\nSaved: {done.path}"
    return result


def register(add: Any) -> None:
    p = add(
        "investigate",
        cmd_investigate,
        "Look before planning: check beliefs on a disposable sample and save a report. "
        "Also: forge investigate demo | show [id] | list.",
    )
    p.add_argument("what", nargs="?", help="what you want, in your words; or demo, show, list")
    p.add_argument("ident", nargs="?", help="show: the report's id (default: the newest)")
    p.add_argument("--sample", metavar="DIR", help="a disposable sample to look at (read-only)")
    p.add_argument(
        "--docs",
        metavar="DIR",
        help="a folder of saved documents to search (read-only; nothing is fetched)",
    )
    p.add_argument(
        "--research",
        choices=("preview", "public"),
        help="public research, off unless given. preview: show the search queries and send "
        "nothing. public: send them to public sources (needs --topic or --approve)",
    )
    p.add_argument(
        "--topic",
        metavar="WORDS",
        help="the public subject to search for, in your words; only these words are sent",
    )
    p.add_argument(
        "--approve", metavar="CODE", help="send exactly the queries a preview showed (its code)"
    )
    p.add_argument(
        "--replay", metavar="DIR", help="a recording of an earlier public search (nothing is sent)"
    )
    p.add_argument(
        "--max-queries", type=int, metavar="N", help="public research: default 4, most 8"
    )
    p.add_argument(
        "--max-sources", type=int, metavar="N", help="public research: default 6, most 12"
    )
    p.add_argument(
        "--research-seconds",
        type=float,
        metavar="S",
        help="public research: seconds in all, default 20, most 60",
    )
    p.add_argument(
        "--no-experiment",
        action="store_true",
        help="do not generate experiments for what the table checks cannot answer",
    )
    p.add_argument(
        "--iterate",
        action="store_true",
        help="after the first pass, design, validate and run follow-up checks for what it left "
        "open, and record what each one changed (off unless given)",
    )
    p.add_argument(
        "--max-rounds", type=int, metavar="N", help="with --iterate: rounds, default 3, most 6"
    )
    p.add_argument(
        "--iterate-seconds",
        type=float,
        metavar="S",
        help="with --iterate: seconds for all rounds together, default 60, most 300",
    )
    p.add_argument("--plan", metavar="FILE", help="a written investigation plan (- for stdin)")
    p.add_argument("--ask", action="store_true", help="have the lead draft the plan (up to $1)")
    p.add_argument("--max-checks", type=int, default=8, metavar="N", help="default 8")
    p.add_argument(
        "--time-limit", type=float, default=5.0, metavar="S", help="seconds per check, default 5"
    )
    p.add_argument("--out", metavar="DIR", help="where reports are kept (default: forge's state)")
