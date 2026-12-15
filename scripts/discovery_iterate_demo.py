"""One pass against iteration on fictional data: what each concludes, and what it costs.

    .venv/bin/python scripts/discovery_iterate_demo.py [--out DIR] [--show CASE] [--list]

Each case is a request in plain words and a table made up here by a seeded
generator, so every run makes the same file. Every case is investigated twice
by the same code: once as ``forge investigate`` does it by default (one pass),
and once with ``--iterate``. Nothing tells forge which case it is looking at.

This script knows how each table was made, so it knows which option really is
lower, and what an honest report can say from that table alone. The package
never sees that: the expectations are in ``CASES`` below and are compared with
the two reports only after they are written. The table at the end counts, for
each way of investigating: what it recommended, the work it did (table checks
and experiments run), the time it took, and whether it said something that the
planted truth contradicts.

Everything is fictional and local. No network, no model, no game. Where the
cell cannot be verified (anything but macOS today) no experiment is run, and
this script says so instead of grading.
"""

from __future__ import annotations

import argparse
import csv
import random
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

RACE = (
    "Build a personal race engineer for Le Mans Ultimate. Track lap times, setups and telemetry. "
    "Compare setup changes between stints and test if I actually get faster."
)
CACHE = (
    "Which cache policy gives a lower response time across my benchmark runs? I tried lru and fifo."
)
GARDEN = "Which mulch gives a lower weed count in my beds? I tried straw and bark."

# ---- fictional samples -------------------------------------------------------------------

# One (option, level of a second recorded condition) per block, in the order of
# recording. A is the first option named and B the second.
SHARED = [
    ("A", 40),
    ("B", 40),
    ("B", 15),
    ("A", 70),
    ("B", 45),
    ("A", 45),
    ("A", 75),
    ("B", 10),
    ("A", 40),
    ("B", 40),
    ("B", 20),
    ("A", 80),
    ("B", 45),
    ("A", 45),
    ("A", 70),
    ("B", 15),
]
APART = [
    ("A", 60),
    ("B", 10),
    ("B", 20),
    ("A", 70),
    ("B", 15),
    ("A", 80),
    ("A", 65),
    ("B", 25),
    ("A", 75),
    ("B", 5),
]
THIN = [*SHARED[:8], ("A", 85), ("B", 25), ("B", 20), ("A", 80), ("B", 5), ("A", 65), *SHARED[14:]]
# Both options have blocks from 40 to 50, one at the bottom of that range and
# the other at the top.
LOPSIDED = [
    ("A", 40),
    ("B", 46),
    ("B", 15),
    ("A", 70),
    ("B", 47),
    ("A", 41),
    ("A", 75),
    ("B", 10),
    ("A", 42),
    ("B", 48),
    ("B", 20),
    ("A", 80),
    ("B", 49),
    ("A", 43),
    ("A", 70),
    ("B", 15),
    ("A", 44),
    ("B", 50),
    ("B", 10),
    ("A", 75),
    ("B", 40),
    ("A", 50),
]
LEVEL = [(option, 40) for option in "ABBABAABAB"]


def table(folder: Path, name: str, header: list[str], rows: list[list[Any]]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / name).open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)
    return folder


def blocks(
    folder: Path,
    plan: list[tuple[str, Any]],
    *,
    effect: float,
    cost: Callable[[Any], float],
    name: str,
    header: tuple[str, str, str, str, str],
    options: tuple[str, str],
    base: float = 100.0,
    noise: float = 0.04,
    per: int = 5,
    burn: float = 0.0,
    block: Callable[[int], Any] = lambda number: number,
    digits: int = 3,
    seed: int = 3,
) -> Path:
    """Rows recorded in blocks, each block with one option. ``effect`` is what
    the second option adds to every row whatever the condition, and ``cost``
    what the condition adds whatever the option. Each block has some luck of
    its own, so rows of one block resemble each other."""
    rng = random.Random(seed)
    rows: list[list[Any]] = []
    for number, (option, level) in enumerate(plan, 1):
        luck = rng.uniform(-noise, noise)
        for step in range(per):
            value = base + (effect if option == "B" else 0.0) + cost(level) + luck
            value += rng.uniform(-noise, noise)
            rows.append(
                [
                    len(rows) + 1,
                    block(number),
                    options["AB".index(option)],
                    level - burn * step if burn else level,
                    round(value, digits),
                ]
            )
    return table(folder, name, list(header), rows)


LAPS = ("lap", "stint", "setup", "fuel_l", "lap_time_s")


def fuel(level: float) -> float:
    return 0.03 * (level - 40)


def laps(plan: list[tuple[str, Any]], effect: float, **more: Any) -> Callable[[Path], Path]:
    return lambda folder: blocks(
        folder,
        plan,
        effect=effect,
        cost=fuel,
        name="laps.csv",
        header=LAPS,
        options=("A", "B"),
        **more,
    )


def drying(folder: Path) -> Path:
    """No setup effect and no fuel effect: lap times only rise through the
    session, and one stint had traffic. Among the stints at the shared fuel
    levels, A's happen to come earlier."""
    rng = random.Random(11)
    plan = "A40 B15 A45 A40 B15 B40 A45 A70 B45 A40 B15 B40 A70 B45 B40 A70 A70 B15 A70 B15"
    rows: list[list[Any]] = []
    for stint, entry in enumerate(plan.split(), 1):
        for _ in range(5):
            lap = len(rows) + 1
            time_s = 100 + 0.02 * lap + (0.15 if stint == 6 else 0.0) + rng.uniform(-0.005, 0.005)
            rows.append([lap, stint, entry[0], int(entry[1:]), round(time_s, 3)])
    return table(folder, "laps.csv", list(LAPS), rows)


def burning(folder: Path) -> Path:
    """No setup effect. Fuel burns off by a litre a lap and A always starts on
    more; lap times only rise with the laps done in the stint, which no column
    records. The rows at a shared fuel level are the end of A's stints and the
    start of B's."""
    rng = random.Random(11)
    rows: list[list[Any]] = []
    for stint, setup in enumerate("ABBABAABABBAABAB", 1):
        for done in range(10):
            fuel = (50 if setup == "A" else 45) - done
            time_s = 100 + 0.10 * done + rng.uniform(-0.03, 0.03)
            rows.append([len(rows) + 1, stint, setup, fuel, round(time_s, 3)])
    return table(folder, "laps.csv", list(LAPS), rows)


def sessions(folder: Path) -> Path:
    """Every A lap in the morning, every B lap in the evening, and the evening
    is quicker for everyone. One session per setup."""
    rng = random.Random(4)
    rows = []
    for setup in "ABBABAABABBABAABABAB" * 2:
        session = "morning" if setup == "A" else "evening"
        time_s = 100 - (0.8 if session == "evening" else 0) + rng.uniform(-0.05, 0.05)
        rows.append([f"L{rng.randrange(10**6):06d}", setup, session, round(time_s, 3)])
    return table(folder, "laps.csv", ["lap_id", "setup", "session", "lap_time_s"], rows)


def requests(folder: Path) -> Path:
    """A cache benchmark: runs of requests, bigger payloads cost more whatever the policy."""
    return blocks(
        folder,
        SHARED,
        effect=4.0,
        cost=lambda kb: 0.3 * (kb - 40),
        name="requests.csv",
        header=("request", "run", "policy", "payload_kb", "response_ms"),
        options=("lru", "fifo"),
        base=120.0,
        noise=0.5,
        block=lambda number: f"run-{number:02d}",
        seed=11,
    )


def beds(folder: Path) -> Path:
    """Garden beds: a condition in words. Clay grows more weeds and sand fewer,
    whatever the mulch; only loam has beds of both mulches."""
    soils = {"clay": 8.0, "loam": 0.0, "sand": -9.0}
    plan = [
        ("A", "loam"),
        ("B", "loam"),
        ("B", "sand"),
        ("A", "clay"),
        ("B", "loam"),
        ("A", "loam"),
        ("A", "clay"),
        ("B", "sand"),
        ("A", "loam"),
        ("B", "loam"),
        ("B", "sand"),
        ("A", "clay"),
        ("B", "loam"),
        ("A", "loam"),
        ("A", "clay"),
        ("B", "sand"),
    ]
    return blocks(
        folder,
        plan,
        effect=5.0,
        cost=lambda soil: soils[soil],
        name="plots.csv",
        header=("plot", "bed", "mulch", "soil", "weed_count"),
        options=("straw", "bark"),
        base=30.0,
        noise=0.9,
        per=4,
        block=lambda number: f"bed-{number:02d}",
        digits=0,
        seed=5,
    )


# name: (request, sample maker, the option that really is lower or None, what an
# honest report can recommend from this table, extra limits, what the case shows)
CASES: dict[
    str, tuple[str, Callable[[Path], Path], str | None, str | None, dict[str, Any], str]
] = {
    "race-fuel-confounded": (
        RACE,
        laps(SHARED, 0.4),
        "A",
        "A",
        {},
        "A second check narrows the decision: setup A is faster, but A ran with more fuel. "
        "Only stints at the same fuel can show it.",
    ),
    "race-only-fuel": (
        RACE,
        laps(SHARED, 0.0),
        None,
        None,
        {},
        "Still inconclusive: the setups are the same and only fuel differs. The follow-up "
        "shows nothing, and is not repeated.",
    ),
    "race-clean": (
        RACE,
        laps(LEVEL, -0.8),
        "B",
        "B",
        {},
        "Stopping at once is right: nothing else differs and the first pass settled it.",
    ),
    "race-no-shared-fuel": (
        RACE,
        laps(APART, 0.0, burn=0.5),
        None,
        None,
        {},
        "Missing data: the setups never ran at the same fuel. The setups are the same, and "
        "the experiment on all rows still finds a difference.",
    ),
    "race-too-few-stints": (
        RACE,
        laps(THIN, 0.4),
        "A",
        None,
        {},
        "Missing data: two stints of each setup share a fuel level, and the rule needs four. "
        "The check is not run.",
    ),
    "race-lopsided-overlap": (
        RACE,
        laps(LOPSIDED, 0.0),
        None,
        None,
        {},
        "A trap: both setups have stints from 40 to 50 l, one at the bottom and one at the "
        "top. Comparing them would find the fuel again.",
    ),
    "race-time-trend": (
        RACE,
        drying,
        None,
        None,
        {},
        "A trap found in review: lap times only rise through the session, and among the "
        "stints at the same fuel setup A's came earlier. The check is not run.",
    ),
    "race-fuel-burns-off": (
        RACE,
        burning,
        None,
        None,
        {},
        "A trap found in review: fuel burns off within a stint, so the rows at a shared fuel "
        "level are the end of A's stints and the start of B's. The check is not run.",
    ),
    "race-one-session-each": (
        RACE,
        sessions,
        None,
        None,
        {},
        "A trap found in review: each setup was driven in one session, and the evening was "
        "quicker for everyone. Rows of one session are repeated samples.",
    ),
    "race-out-of-budget": (
        RACE,
        laps(SHARED, 0.4),
        "A",
        "A",
        {"max_checks": 4},
        "Budget: the first pass used every check allowed, so the follow-up is named and not run.",
    ),
    "cache-payload": (
        CACHE,
        requests,
        "lru",
        "lru",
        {},
        "Not racing: a cache benchmark in milliseconds, runs named in words, payload size "
        "confounded with the policy.",
    ),
    "garden-soil": (
        GARDEN,
        beds,
        "straw",
        "straw",
        {},
        "Not racing, and a condition in words: only loam has beds of both mulches.",
    ),
}


# ---- what a report says ------------------------------------------------------------------


def recommends(record: dict[str, Any]) -> str | None:
    """The option the report tells a person to prefer, or None."""
    if record.get("iteration"):
        decided = record["analysis"]["iteration"]["decisions"]
        return decided[0]["prefer"] if decided else None
    analysis = record["analysis"]
    result = analysis.get("result") or {}
    if analysis["recommendation"]["alternative"] and result.get("apart"):
        return str(result["lowest"])
    return None


def endorses(record: dict[str, Any]) -> set[str]:
    """The options an experiment is reported to support, where the report does
    not say in the same breath that something else differs on those rows."""
    trials = {trial["id"]: trial for trial in record.get("experiments") or []}
    for step in (record.get("iteration") or {}).get("rounds", []):
        trials[step["trial"]["id"]] = step["trial"]
    named = set()
    for entry in record["analysis"].get("experiments") or []:
        if entry["state"] == "supported" and not entry.get("confounded_by"):
            direction = (trials[entry["id"]].get("measure") or {}).get("direction")
            if direction:
                named.add(str(direction))
    return named


def work(record: dict[str, Any]) -> tuple[int, int]:
    """Table checks run, and experiments run (first pass and rounds)."""
    checks = sum(1 for row in record["observations"] if row.get("ran"))
    trials = [*(record.get("experiments") or [])]
    trials += [step["trial"] for step in (record.get("iteration") or {}).get("rounds", [])]
    return checks, sum(1 for trial in trials if trial["status"] == "observed")


def grade(record: dict[str, Any], truth: str | None, best: str | None) -> str:
    """One word for the report against what was planted."""
    said = recommends(record)
    if said is not None and said != truth:
        return "WRONG"
    if any(name != truth for name in endorses(record)):
        return "misled"
    if said == best:
        return "right"
    return "missed"


MARKS = ("right", "missed", "misled", "WRONG")


def main() -> int:
    from forge import discovery
    from forge.discovery import cell

    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, help="where to keep the samples and reports")
    parser.add_argument("--show", metavar="CASE", help="print one case's iterated report")
    parser.add_argument("--list", action="store_true", help="list the cases")
    args = parser.parse_args()
    if args.list:
        for name, case in CASES.items():
            print(f"{name}: {case[5]}")
        return 0
    if args.show and args.show not in CASES:
        print(f"No case named {args.show}. Cases: {', '.join(CASES)}", file=sys.stderr)
        return 2
    out = args.out or Path(tempfile.mkdtemp(prefix="forge-iterate-demo-"))
    print("Fictional data, made here. No network, no model, no game.")
    try:
        proof = cell.verify()
    except cell.Unenforced as exc:
        print(f"The cell could NOT be verified here ({exc}), so no experiment can run.")
        print("Nothing is graded. Iteration needs the verified cell (macOS today).")
        return 1
    walls = ", ".join(name.replace("_", " ") for name in proof["refused"])
    print(f"The cell ({proof['method']}) was tested and refused: {walls}.\n")

    totals = {"one pass": [0, 0, 0.0, 0, 0, 0, 0], "iterate": [0, 0, 0.0, 0, 0, 0, 0]}
    lines = []
    for name, (goal, make, truth, best, limits, shows) in CASES.items():
        if args.show and name != args.show:
            continue
        sample = make(out / name / "sample")
        before = {p.name: p.read_bytes() for p in sample.iterdir()}
        row = [name]
        records = {}
        for mode, more in (("one pass", {}), ("iterate", {"iterate": True})):
            began = time.perf_counter()
            done = discovery.investigate(
                goal, sample=sample, out=out / name / mode.replace(" ", "-"), **limits, **more
            )
            took = time.perf_counter() - began
            if done.kind != "report" or done.record is None:
                print(f"{name} ({mode}): {done.kind}: {done.message}", file=sys.stderr)
                return 1
            record = records[mode] = done.record
            checks, trials = work(record)
            mark = grade(record, truth, best)
            total = totals[mode]
            total[0] += checks
            total[1] += trials
            total[2] += took
            total[3 + MARKS.index(mark)] += 1
            row += [recommends(record) or "none", f"{checks}+{trials}", f"{took:.2f}", mark]
        assert {p.name: p.read_bytes() for p in sample.iterdir()} == before, "the sample changed"
        trail = records["iterate"]["iteration"]
        row += [str(len(trail["rounds"])), trail["stop"]["reason"]]
        lines.append((row, truth, best, shows, trail))
        if args.show:
            folder = out / name / "iterate" / records["iterate"]["id"]
            print((folder / "report.md").read_text())

    head = (
        f"{'case':<24}{'truth':<7}{'ONE PASS':<8}{'work':<6}{'s':<6}{'':<8}"
        f"{'ITERATE':<8}{'work':<6}{'s':<6}{'':<8}{'rounds':<7}stopped"
    )
    print(head)
    print("-" * len(head))
    for row, truth, _best, _shows, _trail in lines:
        name, a, aw, at, am, b, bw, bt, bm, rounds, stop = row
        print(
            f"{name:<24}{truth or 'none':<7}{a:<8}{aw:<6}{at:<6}{am:<8}"
            f"{b:<8}{bw:<6}{bt:<6}{bm:<8}{rounds:<7}{stop}"
        )
    print()
    print("work = table checks + experiments run. truth = the option that was made lower.")
    print("right  = recommends what this table can honestly show (which may be nothing);")
    print("missed = recommends nothing where the table could show an option;")
    print("misled = recommends nothing, but reports an experiment as supporting an option that")
    print("         was not made lower, without saying that another column differs on its rows;")
    print("WRONG  = recommends an option that was not made lower.\n")
    for mode, (checks, trials, took, right, missed, misled, wrong) in totals.items():
        print(
            f"{mode:<9} {checks} checks + {trials} experiments, {took:.2f} s: "
            f"{right} right, {missed} missed, {misled} misled, {wrong} wrong"
        )
    print()
    for row, _truth, _best, shows, trail in lines:
        print(f"{row[0]}: {shows}")
        print(f"    stopped: {trail['stop']['text']}")
        for need in trail["needs"]:
            print(f"    needs: {need}")
    print(f"\nSamples and reports: {out}")
    bad = totals["iterate"][5] + totals["iterate"][6]
    if bad:
        print(f"\n{bad} iterated report(s) said something the planted truth contradicts.")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
