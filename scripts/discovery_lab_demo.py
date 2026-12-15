"""Generated experiments on fictional data: what forge concludes, and when it declines to.

    .venv/bin/python scripts/discovery_lab_demo.py [--out DIR] [--show CASE] [--list]

Each case is a request in plain words and a folder of tables made up here (the
numbers come from a seeded generator, so every run makes the same files). Forge
is given nothing else. It drafts an experiment for what its table checks cannot
answer, has a separate validator read it, proves that the cell it runs in is
closed, runs it, and judges the result by the rule the experiment fixed before
it ran.

This script knows how each sample was made, so it knows what an honest report
has to say. The package never sees that: the expectations are in ``CASES``
below, and are compared with the report only after it is written.

Everything is fictional and local. No network, no model, no game. Where the
cell cannot be verified (anything but macOS today) the experiments are shown
and not run, and this script says so instead of grading them.
"""

from __future__ import annotations

import argparse
import csv
import random
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

RACE = (
    "Build a personal race engineer for Le Mans Ultimate. Track lap times, setups and telemetry. "
    "Give timely spoken coaching on line, braking and release. Compare setup changes virtually "
    "between stints and test if I actually get faster."
)
ESPRESSO = (
    "Help me pull better espresso shots at home. Does a slower pressure ramp give a higher "
    "taste score?"
)
HIVES = "Which feed gives my hives more weight by spring? I tried syrup and fondant."


# ---- fictional samples -------------------------------------------------------------------


def table(folder: Path, name: str, header: list[str], rows: list[list[Any]]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / name).open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)
    return folder


def pulse(
    start: float, rise: float, hold: float, fall: float, step: float
) -> list[tuple[float, float]]:
    """One press of a pedal (or one ramp of a pump): up, held, down to nothing."""
    out = []
    for index in range(round((rise + hold + fall) / step) + 2):
        t = index * step
        if t < rise:
            level = t / rise
        elif t <= rise + hold:
            level = 1.0
        else:
            level = max(0.0, 1 - (t - rise - hold) / fall)
        out.append((round(start + t, 3), round(level, 4)))
    return out


def session(
    folder: Path,
    *,
    laps: int = 14,
    effect: float = -2.0,
    release: str = "mixed",
    drift: float = 0.0,
    seed: int = 5,
) -> Path:
    """Laps with a brake trace each. ``effect``: what one more second of brake
    release adds to the lap time. ``release``: "mixed", "growing" (longer every
    lap) or "same". ``drift``: what every further lap adds whatever is done."""
    rng = random.Random(seed)
    times = [round(0.2 + 0.6 * i / max(1, laps - 1), 3) for i in range(laps)]
    if release == "mixed":
        rng.shuffle(times)
    elif release == "same":
        times = [0.4] * laps
    lap_rows, trace = [], []
    clock = 0.0
    for lap in range(1, laps + 1):
        fall = times[lap - 1]
        for _ in range(2):
            clock += 1.0
            for when, level in pulse(clock, 0.2, 0.3, fall, 0.05):
                trace.append([lap, when, round(180 - 80 * level, 1), level])
            clock = trace[-1][1]
        noise = rng.uniform(-0.05, 0.05)
        lap_rows.append([lap, 40, round(100 + effect * (fall - 0.5) + drift * lap + noise, 3)])
    table(folder, "laps.csv", ["lap", "fuel_l", "lap_time_s"], lap_rows)
    return table(folder, "telemetry.csv", ["lap", "time_s", "speed_kph", "brake"], trace)


def stints(
    folder: Path,
    order: str,
    *,
    effect: float = -0.8,
    luck: dict[int, float] | None = None,
    per_stint: int = 5,
    seed: int = 2,
) -> Path:
    """Laps in stints, one setup per stint. ``effect``: what setup B adds to a
    lap. ``luck``: what a whole stint adds whatever the setup."""
    rng = random.Random(seed)
    rows: list[list[Any]] = []
    for number, setup in enumerate(order, 1):
        shared = (luck or {}).get(number, 0.0)
        for _ in range(per_stint):
            time = 100 + (effect if setup == "B" else 0.0) + shared + rng.uniform(-0.05, 0.05)
            rows.append([len(rows) + 1, number, setup, 40, round(time, 3)])
    return table(folder, "laps.csv", ["lap", "stint", "setup", "fuel_l", "lap_time_s"], rows)


def shots(folder: Path, *, count: int = 12, effect: float = 1.5, seed: int = 9) -> Path:
    """Espresso shots with a pressure trace each. ``effect``: what one more
    second of ramp adds to the taste score."""
    rng = random.Random(seed)
    ramps = [round(1.0 + 4.0 * i / (count - 1), 2) for i in range(count)]
    rng.shuffle(ramps)
    rows, trace = [], []
    for shot, ramp in enumerate(ramps, 1):
        for when, level in pulse(1.0, ramp, 6.0, 1.0, 0.25):
            trace.append([shot, when, round(9 * level, 3)])
        rows.append([shot, 18.0, round(5 + effect * (ramp - 3) + rng.uniform(-0.2, 0.2), 2)])
    table(folder, "shots.csv", ["shot", "dose_g", "taste_score"], rows)
    return table(folder, "pressure.csv", ["shot", "time_s", "pressure_bar"], trace)


def hives(folder: Path) -> Path:
    """Hives in ten yards, one feed per yard: fondant yards are 3 kg lighter."""
    rng = random.Random(4)
    rows: list[list[Any]] = []
    for yard, feed in enumerate(["syrup", "fondant"] * 5, 1):
        for _ in range(4):
            weight = 20 + (3.0 if feed == "syrup" else 0.0) + rng.uniform(-0.4, 0.4)
            rows.append([len(rows) + 1, f"yard-{yard}", feed, round(weight, 2)])
    return table(folder, "hives.csv", ["hive", "yard", "feed", "weight_kg"], rows)


LUCK = {1: 0.3, 2: -0.3, 3: 0.3, 4: -0.3, 5: 0.3, 6: -0.3}
# name: (request, how the sample is made, which experiment, the state an honest
# report gives it, whether a recommendation may stand, and how the sample was made)
CASES: dict[str, tuple[str, Any, str, str, bool | None, str]] = {
    "release-matters": (
        RACE,
        lambda d: session(d),
        "relate",
        "supported",
        None,
        "14 laps; a longer brake release was made to shorten lap time; release varied in no order",
    ),
    "release-no-effect": (
        RACE,
        lambda d: session(d, effect=0.0),
        "relate",
        "not_shown",
        None,
        "NEGATIVE CONTROL: the same 14 laps, and the release was given no effect at all",
    ),
    "release-six-laps": (
        RACE,
        lambda d: session(d, laps=6),
        "relate",
        "inconclusive",
        None,
        "INCONCLUSIVE: a real effect, but only 6 laps: it looks clear and is too few to count",
    ),
    "release-never-varies": (
        RACE,
        lambda d: session(d, release="same"),
        "relate",
        "inconclusive",
        None,
        "INCONCLUSIVE: every lap released the brake the same way, so nothing could show",
    ),
    "release-with-a-drying-track": (
        RACE,
        lambda d: session(d, release="growing", effect=0.0, drift=-0.2),
        "relate",
        "control_failed",
        None,
        "MISLEADING: the release has no effect, but it got longer every lap while every lap "
        "got quicker anyway. The raw correlation is nearly perfect",
    ),
    "setup-three-stints-each": (
        RACE,
        lambda d: stints(d, "ABABAB", effect=0.0, luck=LUCK),
        "compare",
        "inconclusive",
        False,
        "MISLEADING: the setups are equal. Luck put the quick stints on B, so all 15 laps of B "
        "beat all 15 laps of A, and the table checks recommend B",
    ),
    "setup-five-stints-each": (
        RACE,
        lambda d: stints(d, "ABBABAABAB", effect=-0.8),
        "compare",
        "supported",
        True,
        "setup B was made 0.8 s quicker; five stints each, in a mixed order",
    ),
    "setup-first-then-second": (
        RACE,
        lambda d: stints(d, "AAAABBBB", effect=-0.8),
        "compare",
        "control_failed",
        False,
        "MISLEADING ORDER: B really is quicker here, but all of A was driven before all of B, "
        "so it cannot be told from the track getting quicker",
    ),
    "espresso-ramp": (
        ESPRESSO,
        lambda d: shots(d),
        "relate",
        "supported",
        None,
        "UNRELATED SUBJECT: 12 shots; a slower pressure ramp was made to taste better",
    ),
    "hives-feed": (
        HIVES,
        lambda d: hives(d),
        "compare",
        "supported",
        # The table checks cannot recommend here (feed and yard move together);
        # only the experiment that counts each yard once separates the feeds.
        False,
        "UNRELATED SUBJECT: ten yards, one feed per yard; syrup yards were made 3 kg heavier",
    ),
}
STATES = {
    "supported": "supported",
    "contradicted": "contradicted",
    "not_shown": "no effect shown",
    "inconclusive": "inconclusive",
    "control_failed": "withheld (a control failed)",
    "not_run": "not run",
}


def matches(name: str, trial: dict[str, Any], advice: dict[str, Any]) -> bool:
    """Grade the effect actually planted, including which way it goes."""
    _, _, _, expected, keeps, _ = CASES[name]
    if trial["verdict"]["state"] != expected:
        return False
    if keeps is not None and keeps != bool(advice["alternative"]):
        return False
    if expected != "supported":
        return True
    measured = trial.get("measure") or {}
    if name in ("release-matters", "espresso-ramp"):
        sign = -1 if name == "release-matters" else 1
        return sign * measured.get("effect", 0) > 0
    return (
        measured.get("direction") == {"setup-five-stints-each": "B", "hives-feed": "fondant"}[name]
    )


def main() -> int:
    from forge import discovery
    from forge.discovery import cell

    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, help="where to keep the samples and reports")
    parser.add_argument("--show", metavar="CASE", help="print one case's whole report")
    parser.add_argument("--list", action="store_true", help="list the cases")
    args = parser.parse_args()
    if args.list:
        for name, case in CASES.items():
            print(f"{name}: {case[5]}")
        return 0
    if args.show and args.show not in CASES:
        print(f"No case named {args.show}. Cases: {', '.join(CASES)}", file=sys.stderr)
        return 2
    out = args.out or Path(tempfile.mkdtemp(prefix="forge-lab-demo-"))
    try:
        proof = cell.verify()
        closed = ""
    except cell.Unenforced as exc:
        proof, closed = None, str(exc)
    print("Fictional data, made here. No network, no model, no game.")
    if proof:
        walls = ", ".join(name.replace("_", " ") for name in proof["refused"])
        print(f"The cell ({proof['method']}) was tested and refused: {walls}.\n")
    else:
        print(f"The cell could NOT be verified here: {closed}")
        print("So the experiments below are drafted, checked and shown, and none is run.\n")
    wrong = 0
    for name, (request, make, op, expected, _keeps, made) in CASES.items():
        if args.show and name != args.show:
            continue
        sample = make(out / name / "sample")
        done = discovery.investigate(request, sample=sample, out=out / name / "reports")
        if done.kind != "report" or done.record is None:
            print(f"[{name}] no report: {done.message}")
            wrong += 1
            continue
        record = done.record
        trials = [t for t in record["experiments"] if t["spec"]["steps"][-1]["op"] == op]
        print(f"[{name}]\n  How the sample was made: {made}.")
        if not trials:
            print("  NO EXPERIMENT WAS DRAFTED.")
            wrong += 1
            continue
        found = trials[0]
        state = found["verdict"]["state"]
        advice = record["analysis"]["recommendation"]
        print(f"  Experiment: {found['spec']['question']}")
        print(f"  Result: {STATES[state]}. {found['verdict']['text']}")
        print(
            "  Recommendation: "
            + ("stands" if advice["alternative"] else "none")
            + f". Next: {record['analysis']['next_check']}"
        )
        if proof is None:
            print("  Not graded: nothing ran.")
        else:
            good = matches(name, found, advice)
            wrong += not good
            print(f"  {'AS IT SHOULD BE' if good else 'WRONG'}: an honest report says {expected}.")
        print(f"  Report: {out / name / 'reports' / record['id'] / 'report.md'}\n")
        if args.show:
            print(done.message)
    if proof is None:
        print("Nothing was run, so nothing was graded.")
        return 0
    shown = 1 if args.show else len(CASES)
    print(f"{shown - wrong} of {shown} reports say what an honest report has to say.")
    return 1 if wrong else 0


if __name__ == "__main__":
    raise SystemExit(main())
